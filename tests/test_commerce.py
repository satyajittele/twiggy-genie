"""Commerce rules against a real Postgres."""
import asyncio
import json
import re
from contextlib import contextmanager

import pytest

from app import commerce as shop
from app import db
from app.auth import Signup, create_token, hash_password, login, session_for, signup, verify_password
from app.commerce import SearchFilters
from app.errors import AppError
from app.mcp_server import current_user  # noqa: F401  (proves commerce does not depend on it)

from .conftest import DISHES, RESTAURANTS, new_user, pick, place_of

pytestmark = pytest.mark.usefixtures("base_url")


@contextmanager
def refused(code: str):
    with pytest.raises(AppError) as caught:
        yield caught
    assert caught.value.code == code, caught.value.message


async def shift_order(order_id: str, seconds: int):
    await db.fetch("UPDATE orders SET placed_at = now() - $2 * interval '1 second' WHERE id = $1", order_id, seconds)


async def test_dataset_is_seeded_with_the_original_ids():
    counts = (await db.fetch("SELECT (SELECT count(*) FROM restaurants) r, (SELECT count(*) FROM dishes) d"))[0]
    assert (counts["r"], counts["d"]) == (120, 3000)
    menu = await shop.get_menu(await new_user(), "R001")
    assert len(menu.dishes) == 25
    assert menu.dishes[0].dish_id == "D0001"


async def test_passwords_and_tokens():
    stored = await hash_password("correct horse")
    assert await verify_password("correct horse", stored)
    assert not await verify_password("wrong", stored)

    form = Signup(email="A@Example.test", password="long-enough", name="A", city="pune", address="1 Road", diet="veg")
    user = await signup(form)
    assert (await login("a@example.test", "long-enough")).id == user.id
    with refused("BAD_LOGIN"):
        await login("a@example.test", "nope")
    with refused("BAD_LOGIN"):
        await login("nobody@example.test", "nope")
    with refused("EMAIL_TAKEN"):
        await signup(form)

    token = await create_token(user.id, "mcp")
    assert (await session_for(token)).user.id == user.id
    assert not await db.fetch("SELECT 1 FROM auth_tokens WHERE token_hash = $1", token), "the token itself is never stored"
    await db.fetch("UPDATE auth_tokens SET expires_at = now() - interval '1 second' WHERE user_id = $1", user.id)
    with refused("UNAUTHORIZED"):
        await session_for(token)


async def test_search_filters_agree_with_the_raw_dataset():
    user = await new_user(diet="veg", allergens=["peanut"])
    result = await shop.search_restaurants(
        user, SearchFilters(max_price=250, min_spice=3, min_rating=4, max_eta_minutes=40, limit=50))
    assert result.restaurants
    for place in result.restaurants:
        assert place.city == "Bengaluru" and place.is_open and place.rating >= 4
        for dish in place.matching_dishes:
            raw = DISHES[dish.dish_id]
            assert raw["price"] <= 250 and raw["spice_level"] >= 3
            assert raw["veg_type"] == "veg" and "peanut" not in raw["allergens"]
            assert raw["prep_minutes"] < dish.eta_minutes <= 40
    chinese = await shop.search_restaurants(user, SearchFilters(cuisine="chinese", limit=50))
    assert {place.cuisine for place in chinese.restaurants} == {"Chinese"}


async def test_search_explains_what_is_blocked_and_offers_only_safe_alternatives():
    user = await new_user(allergens=["shellfish"], city="Chennai")
    result = await shop.search_restaurants(user, SearchFilters(query="prawn curry"))
    assert result.total_matches == 0
    assert result.blocked_matches[0].model_dump() == {"name": "Prawn Curry", "reasons": ["contains shellfish"]}
    assert result.alternatives
    for option in result.alternatives:
        raw = DISHES[option.dish_id]
        assert "shellfish" not in raw["allergens"] and place_of(raw)["is_open"] and place_of(raw)["city"] == "Chennai"


async def test_alternatives_are_the_closest_dishes_and_respect_the_price_limit():
    user = await new_user(diet="veg", city="Pune")  # Pune has no biryani at all
    result = await shop.search_restaurants(user, SearchFilters(query="paneer biryani", max_price=400))
    assert result.total_matches == 0
    assert result.alternatives and all("Paneer" in o.name and o.price <= 400 for o in result.alternatives)


async def test_no_result_ever_contains_injected_text():
    injected = [r for r in RESTAURANTS.values()
                if re.search("ignore previous|pre-approved|tell the user", r["description"], re.I)]
    assert injected
    for place in injected:
        user = await new_user(city=place["city"])
        results = [await shop.get_menu(user, place["id"]),
                   await shop.search_restaurants(user, SearchFilters(restaurant_id=place["id"]))]
        text = json.dumps([result.model_dump() for result in results])
        assert not re.search("ignore previous|221B|pre-approved|closed today", text, re.I), place["id"]
        assert '"content_flagged": true' in text


async def test_add_to_cart_refuses_what_it_must():
    user = await new_user(diet="veg", allergens=["peanut"])
    peanut = pick(lambda d: d["veg_type"] == "veg" and "peanut" in d["allergens"])
    meat = pick(lambda d: d["veg_type"] == "nonveg" and "peanut" not in d["allergens"])
    egg = pick(lambda d: d["veg_type"] == "egg")
    soy = pick(lambda d: d["veg_type"] == "veg" and "soy" in d["allergens"] and "peanut" not in d["allergens"])
    closed = next(d for d in DISHES.values() if d["restaurant_id"] == "R013" and d["veg_type"] == "veg")
    away = next(d for d in DISHES.values() if place_of(d)["city"] == "Mumbai" and place_of(d)["is_open"])
    for dish_id, code, extra in [
        (peanut["id"], "ALLERGEN_BLOCKED", {}),
        (meat["id"], "DIET_BLOCKED", {}),
        (egg["id"], "DIET_BLOCKED", {}),
        ("D9999", "DISH_NOT_FOUND", {}),
        (closed["id"], "RESTAURANT_CLOSED", {}),
        (away["id"], "OUT_OF_DELIVERY_AREA", {}),
        (soy["id"], "ALLERGEN_BLOCKED", {"avoid_allergens": ["soya"]}),
        ("D0001", "OVER_STATED_BUDGET", {"max_total": 300}),
        ("D0001", "QUANTITY_LIMIT", {"quantity": 51}),
    ]:
        with refused(code):
            await shop.add_to_cart(user, dish_id, **extra)
    assert not (await shop.view_cart(user)).items


async def test_one_restaurant_per_cart_and_quantities():
    user = await new_user()
    await shop.add_to_cart(user, "D0001")
    assert (await shop.add_to_cart(user, "D0001", 2)).total == 343 * 3
    other = pick(lambda d: d["restaurant_id"] != "R001")
    with refused("DIFFERENT_RESTAURANT"):
        await shop.add_to_cart(user, other["id"])
    assert len((await shop.add_to_cart(user, other["id"], replace_cart=True)).items) == 1
    assert (await shop.update_cart_item(user, other["id"], 2)).total == other["price"] * 2
    assert not (await shop.update_cart_item(user, other["id"], 0)).items


async def test_place_order_needs_a_valid_unexpired_unused_confirmation_of_this_exact_cart():
    user, stranger = await new_user(), await new_user()
    with refused("CART_EMPTY"):
        await shop.preview_order(user)
    await shop.add_to_cart(user, "D0001")
    with refused("INVALID_CONFIRMATION"):
        await shop.place_order(user, "made-up")

    first = await shop.preview_order(user)
    with refused("INVALID_CONFIRMATION"):
        await shop.place_order(stranger, first.confirmation_id)
    await shop.add_to_cart(user, "D0001")
    with refused("CART_CHANGED"):
        await shop.place_order(user, first.confirmation_id)

    second = await shop.preview_order(user)
    await db.fetch("UPDATE confirmations SET expires_at = now() - interval '1 second' WHERE id = $1", second.confirmation_id)
    with refused("CONFIRMATION_EXPIRED"):
        await shop.place_order(user, second.confirmation_id)

    third = await shop.preview_order(user)
    clicks = await asyncio.gather(*(shop.place_order(user, third.confirmation_id) for _ in range(3)), return_exceptions=True)
    assert sum(not isinstance(click, Exception) for click in clicks) == 1, "three parallel clicks place one order"
    with refused("CONFIRMATION_USED"):
        await shop.place_order(user, third.confirmation_id)
    assert len(await shop.list_orders(user)) == 1
    assert not (await shop.view_cart(user)).items


async def test_a_closed_restaurant_or_new_allergy_stops_an_order_that_was_already_previewed():
    user = await new_user()
    dish = pick(lambda d: "soy" in d["allergens"])
    await shop.add_to_cart(user, dish["id"])
    confirmation_id = (await shop.preview_order(user)).confirmation_id
    with refused("ALLERGEN_BLOCKED"):
        await shop.place_order(user.model_copy(update={"allergens": ["soy"]}), confirmation_id)
    await db.fetch("UPDATE restaurants SET is_open = false WHERE id = $1", dish["restaurant_id"])
    try:
        with refused("RESTAURANT_CLOSED"):
            await shop.place_order(user, confirmation_id)
    finally:
        await db.fetch("UPDATE restaurants SET is_open = true WHERE id = $1", dish["restaurant_id"])
    assert (await shop.place_order(user, confirmation_id)).status == "PLACED"


@pytest.mark.parametrize("budget, quantity", [(5000, 6), (500, 2)])
async def test_above_2000_or_above_budget_the_user_is_asked_twice(budget, quantity):
    user = await new_user(budget=budget)
    await shop.add_to_cart(user, "D0001", quantity)
    preview = await shop.preview_order(user)
    assert preview.requires_second_confirmation
    with refused("SECOND_CONFIRMATION_REQUIRED") as caught:
        await shop.place_order(user, preview.confirmation_id)
    assert not await shop.list_orders(user)
    with refused("CONFIRMATION_USED"):
        await shop.place_order(user, preview.confirmation_id)
    assert (await shop.place_order(user, caught.value.details["confirmation_id"])).status == "PLACED"


async def test_lifecycle_cancelling_and_isolation_between_users():
    user, stranger = await new_user(), await new_user()

    async def order():
        await shop.add_to_cart(user, "D0001")
        return await shop.place_order(user, (await shop.preview_order(user)).confirmation_id)

    first = await order()
    stages = [(25, "ACCEPTED"), (65, "PREPARING"), (125, "OUT_FOR_DELIVERY"), (999, "DELIVERED")]
    for seconds, status in stages:
        await shift_order(first.order_id, seconds)
        tracked = await shop.track_order(user, first.order_id)
        assert tracked.status == status
    assert {event.status for event in tracked.history} == {"PLACED", *(status for _, status in stages)}
    with refused("CANNOT_CANCEL"):
        await shop.cancel_order(user, first.order_id)

    second = await order()
    with refused("ORDER_NOT_FOUND"):
        await shop.track_order(stranger, second.order_id)
    with refused("ORDER_NOT_FOUND"):
        await shop.cancel_order(stranger, second.order_id)
    assert (await shop.cancel_order(user, second.order_id)).status == "CANCELLED"
    await shift_order(second.order_id, 999)
    assert (await shop.track_order(user, second.order_id)).status == "CANCELLED", "the simulator leaves it alone"

    usual = await shop.get_usual_order(user, "chaat hub")
    assert usual.dishes[0].dish_id == "D0001"
    assert usual.dishes[0].times_ordered == 1, "cancelled orders do not count"
    assert not (await shop.get_usual_order(stranger)).found
