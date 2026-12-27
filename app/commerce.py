"""Twiggy Commerce: search, menus, carts and orders.

Every function takes the signed-in user first. No function accepts a user id from outside,
which is what keeps one user's cart and orders invisible to everyone else.
"""
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from . import db
from .config import CONFIRMATION_TTL_SECONDS, HIGH_VALUE_LIMIT, MAX_QUANTITY_PER_DISH
from .errors import AppError
from .events import publish
from .format import rupees
from .geo import distance_km, eta_minutes, travel_minutes
from .guardrails import Diet, Rules, check_dish, safe_description, tighten, untracked_allergens
from .models import (
    BlockedMatch, Cart, CartItem, Dish, Menu, Option, Order, OrderEvent, OrderItem, Preview, Restaurant,
    RestaurantRef, SearchHit, SearchResult, User, UsualDish, UsualOrder,
)
from .simulator import advance_order, schedule_order
from .taxonomy import FOOD_WORDS, DishType, base_name, is_dish_type, tokenise


def rules_for(user: User, diet: str | None = None, avoid_allergens: list[str] | None = None) -> Rules:
    """The profile, plus anything stricter that was stated for this request."""
    return tighten(Rules(user.diet, user.allergens), diet, avoid_allergens)


# ---------- views: database rows -> what we return ----------
def _dish_view(row, rules: Rules, km: float) -> Dish:
    reasons = [violation.reason for violation in check_dish(row, rules)]
    return Dish(
        dish_id=row["id"], name=row["name"], price=row["price"], veg_type=row["veg_type"],
        jain_friendly=row["jain_friendly"], spice_level=row["spice_level"], allergens=row["allergens"],
        prep_minutes=row["prep_minutes"], rating=row["rating"],
        eta_minutes=eta_minutes(row["prep_minutes"], km), allowed=not reasons, blocked_reasons=reasons,
    )


def _restaurant_fields(row, km: float) -> dict:
    """`row` has the restaurant columns, with id, name and rating prefixed by r_ (see _RESTAURANT)."""
    return dict(
        restaurant_id=row["r_id"], name=row["r_name"], city=row["city"], cuisine=row["cuisine"],
        description=safe_description(row["cuisine"], row["city"]), content_flagged=row["content_flagged"],
        rating=row["r_rating"], price_band=row["price_band"], open_hours=row["open_hours"],
        is_open=row["is_open"], distance_km=round(km, 1),
    )


# Fixed text, shared by two queries. User input only ever travels as $1, $2 parameters.
_RESTAURANT = """r.id AS r_id, r.name AS r_name, r.rating AS r_rating, r.city, r.cuisine, r.content_flagged,
                 r.price_band, r.open_hours, r.is_open, r.lat, r.lng"""


def _km(user: User, row) -> float:
    return distance_km(user.lat, user.lng, row["lat"], row["lng"])


# ---------- search ----------
class SearchFilters(BaseModel):
    query: str | None = Field(None, max_length=100)
    dish: str | None = Field(None, max_length=100)
    cuisine: str | None = Field(None, max_length=40)
    dish_type: DishType | None = None
    veg: bool = False
    min_price: int | None = None
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    restaurant_id: str | None = None
    include_closed: bool = False
    sort_by: Literal["relevance", "rating", "price", "eta"] = "relevance"
    limit: int = Field(8, ge=1, le=50)
    avoid_allergens: list[str] = []
    diet: Diet | None = None


# Words that say nothing about which dish is wanted.
_FILLER = set(
    "a an the some something anything any for from of with and or in me my i want need get order food dish "
    "meal lunch dinner restaurant please good best nice veg vegetarian nonveg spicy".split()
)


def _words(text: str | None) -> list[str]:
    return [word for word in tokenise(text or "") if word not in _FILLER]


def _contains(text: str, words: list[str]) -> bool:
    return set(words) <= set(tokenise(text))


async def search_restaurants(user: User, filters: SearchFilters | None = None) -> SearchResult:
    filters = filters or SearchFilters()
    result = await _search(user, filters)
    if not result.total_matches and not filters.restaurant_id:
        result.alternatives = await _closest_dishes(user, filters)
    return result


async def _closest_dishes(user: User, filters: SearchFilters) -> list[Option]:
    """What to offer when nothing matches. Safe, orderable dishes only, so nobody has to invent one.

    The closest thing to "paneer biryani" is another paneer dish, so the words are tried one by one.
    The price limit and the safety rules still hold. The time limit does not: each option has its ETA.
    """
    keep = filters.model_dump(include={"max_price", "veg", "avoid_allergens", "diet"})
    words = [w for w in dict.fromkeys(_words(f"{filters.dish or ''} {filters.query or ''}")) if w in FOOD_WORDS]
    attempts = [{"dish": word} for word in words]
    if filters.dish_type:
        attempts.append({"dish_type": filters.dish_type})
    attempts.append({"dish_type": "main"})
    for attempt in attempts:
        found = await _search(user, SearchFilters(**keep, **attempt, limit=3))
        if found.restaurants:
            return [option_from(hit) for hit in found.restaurants]
    return []


def option_from(hit: SearchHit) -> Option:
    best = hit.matching_dishes[0]
    return Option(dish_id=best.dish_id, name=best.name, price=best.price, eta_minutes=best.eta_minutes,
                  restaurant=hit.name, restaurant_id=hit.restaurant_id)


async def _search(user: User, filters: SearchFilters) -> SearchResult:
    rules = rules_for(user, filters.diet, filters.avoid_allergens)
    rows = await db.fetch(
        f"""SELECT d.*, {_RESTAURANT} FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
            WHERE r.city = $1
              AND ($2::boolean OR r.is_open)
              AND ($3::text IS NULL OR lower(r.cuisine) = lower($3))
              AND ($4::float8 IS NULL OR r.rating >= $4)
              AND ($5::text IS NULL OR r.id = $5)
              AND ($6::int IS NULL OR d.price <= $6)
              AND ($7::int IS NULL OR d.price >= $7)
              AND ($8::int IS NULL OR d.spice_level >= $8)
              AND ($9::int IS NULL OR d.spice_level <= $9)
              AND (NOT $10::boolean OR d.veg_type = 'veg')""",
        user.city, filters.include_closed, filters.cuisine, filters.min_rating, filters.restaurant_id,
        filters.max_price, filters.min_price, filters.min_spice, filters.max_spice, filters.veg,
    )
    dish_words, query_words = _words(filters.dish), _words(filters.query)
    # "biryani" should find biryani, not a rasmalai from "Biryani Express": restaurant names
    # only count when no dish has the words.
    query_is_dish = any(_contains(row["name"], query_words) for row in rows)

    found: dict[str, tuple] = {}  # restaurant id -> (row, km, dishes)
    blocked: dict[str, list[str]] = {}
    for row in rows:
        if not _contains(row["name"], dish_words):
            continue
        if not _contains(row["name"] if query_is_dish else f"{row['r_name']} {row['cuisine']}", query_words):
            continue
        if filters.dish_type and not is_dish_type(row["name"], filters.dish_type):
            continue
        km = _km(user, row)
        dish = _dish_view(row, rules, km)
        if filters.max_eta_minutes and dish.eta_minutes > filters.max_eta_minutes:
            continue
        if not dish.allowed:
            blocked[base_name(dish.name)] = dish.blocked_reasons
            continue
        found.setdefault(row["r_id"], (row, km, []))[2].append(dish)

    dish_order = {
        "price": lambda dish: dish.price,
        "eta": lambda dish: dish.eta_minutes,
    }.get(filters.sort_by, lambda dish: (-dish.rating, dish.price))
    hits = []
    for row, km, dishes in found.values():
        dishes.sort(key=dish_order)
        hits.append(SearchHit(**_restaurant_fields(row, km), matching_dishes=dishes[:5],
                              eta_minutes=min(dish.eta_minutes for dish in dishes)))
    hits.sort(key={
        "price": lambda hit: hit.matching_dishes[0].price,
        "eta": lambda hit: hit.eta_minutes,
        "rating": lambda hit: -hit.rating,
        # How good the restaurant and its best matching dish are, minus a small cost for distance.
        "relevance": lambda hit: hit.distance_km * 0.05 - hit.rating - hit.matching_dishes[0].rating,
    }[filters.sort_by])
    return SearchResult(
        total_matches=len(hits), restaurants=hits[:filters.limit], alternatives=[],
        blocked_matches=[BlockedMatch(name=name, reasons=reasons) for name, reasons in list(blocked.items())[:5]],
    )


async def get_menu(user: User, restaurant_id: str, avoid_allergens: list[str] | None = None,
                   diet: str | None = None) -> Menu:
    rows = await db.fetch(
        f"""SELECT d.*, {_RESTAURANT} FROM restaurants r JOIN dishes d ON d.restaurant_id = r.id
            WHERE r.id = $1 ORDER BY d.id""", restaurant_id)
    if not rows:
        raise AppError("RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id}.", 404)
    km = _km(user, rows[0])
    rules = rules_for(user, diet, avoid_allergens)
    return Menu(
        restaurant=Restaurant(**_restaurant_fields(rows[0], km)),
        delivers_to_you=rows[0]["city"] == user.city,
        dishes=[_dish_view(row, rules, km) for row in rows],
    )


# ---------- cart ----------
async def _cart_rows(q, user: User) -> list:
    """`q` is an open transaction, or the db module when no transaction is needed."""
    return await q.fetch(
        """SELECT c.quantity, c.added_by, d.*, r.name AS r_name, r.city, r.is_open, r.lat, r.lng
           FROM cart_items c JOIN dishes d ON d.id = c.dish_id JOIN restaurants r ON r.id = d.restaurant_id
           WHERE c.user_id = $1 ORDER BY c.created_at, d.id""", user.id)


def _total(rows) -> int:
    return sum(row["price"] * row["quantity"] for row in rows)


def _cart_view(user: User, rows) -> Cart:
    total = _total(rows)
    warnings = []
    if total > user.budget:
        warnings.append(f"Total {rupees(total)} is above your usual budget of {rupees(user.budget)}.")
    unknown = untracked_allergens(user.allergens)
    if rows and unknown:
        warnings.append(f"Restaurants do not label {', '.join(unknown).replace('_', ' ')}, so please check with them.")
    return Cart(
        restaurant=RestaurantRef(restaurant_id=rows[0]["restaurant_id"], name=rows[0]["r_name"]) if rows else None,
        items=[CartItem(
            dish_id=row["id"], name=row["name"], quantity=row["quantity"], unit_price=row["price"],
            line_total=row["price"] * row["quantity"], veg_type=row["veg_type"], spice_level=row["spice_level"],
            allergens=row["allergens"], added_by=row["added_by"],
        ) for row in rows],
        total=total, budget=user.budget, over_budget=total > user.budget,
        # Dishes are cooked in parallel, so the slowest one decides.
        eta_minutes=max(row["prep_minutes"] for row in rows) + travel_minutes(_km(user, rows[0])) if rows else None,
        warnings=warnings,
    )


async def view_cart(user: User) -> Cart:
    return _cart_view(user, await _cart_rows(db, user))


async def _lock_user(tx, user: User):
    """Serialises everything that touches one user's cart, so parallel calls cannot race."""
    await tx.execute("SELECT id FROM users WHERE id = $1 FOR UPDATE", user.id)


def _require_orderable(row, user: User, rules: Rules):
    if not row["is_open"]:
        raise AppError("RESTAURANT_CLOSED", f"{row['r_name']} is closed and cannot take orders.", 409)
    if row["city"] != user.city:
        raise AppError("OUT_OF_DELIVERY_AREA",
                       f"{row['r_name']} is in {row['city']} and does not deliver to {user.city}.", 409)
    violations = check_dish(row, rules)
    if violations:
        reasons = [violation.reason for violation in violations]
        raise AppError(violations[0].code, f"{row['name']} was refused: it {' and '.join(reasons)}.", 409,
                       dish_id=row["id"], reasons=reasons)


def _require_quantity(quantity: int):
    if quantity > MAX_QUANTITY_PER_DISH:
        raise AppError("QUANTITY_LIMIT", f"At most {MAX_QUANTITY_PER_DISH} of one dish per order.")


async def add_to_cart(
    user: User, dish_id: str, quantity: int = 1, *, max_total: int | None = None, replace_cart: bool = False,
    avoid_allergens: list[str] | None = None, diet: str | None = None, added_by: str = "",
) -> Cart:
    async with db.transaction() as tx:
        await _lock_user(tx, user)
        dish = await tx.fetchrow(
            """SELECT d.*, r.name AS r_name, r.city, r.is_open
               FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id WHERE d.id = $1""", dish_id)
        if dish is None:
            raise AppError("DISH_NOT_FOUND", f"No dish with id {dish_id}.", 404)
        _require_orderable(dish, user, rules_for(user, diet, avoid_allergens))

        if replace_cart:
            await tx.execute("DELETE FROM cart_items WHERE user_id = $1", user.id)
        cart = await _cart_rows(tx, user)
        if cart and cart[0]["restaurant_id"] != dish["restaurant_id"]:
            raise AppError(
                "DIFFERENT_RESTAURANT",
                f"The cart has items from {cart[0]['r_name']}. One order can only come from one restaurant. "
                "Ask the user, then retry with replace_cart: true to start a new cart.", 409)
        _require_quantity(quantity + sum(row["quantity"] for row in cart if row["id"] == dish_id))
        new_total = _total(cart) + dish["price"] * quantity
        if max_total and new_total > max_total:
            raise AppError(
                "OVER_STATED_BUDGET",
                f"Adding {quantity} x {dish['name']} makes the total {rupees(new_total)}, "
                f"above the {rupees(max_total)} asked for.", 409)
        await tx.execute(
            """INSERT INTO cart_items (user_id, dish_id, added_by, quantity) VALUES ($1, $2, $3, $4)
               ON CONFLICT (user_id, dish_id, added_by) DO UPDATE SET quantity = cart_items.quantity + $4""",
            user.id, dish_id, added_by, quantity)
        return _cart_view(user, await _cart_rows(tx, user))


async def update_cart_item(user: User, dish_id: str, quantity: int) -> Cart:
    """Sets the owner's quantity of a dish already in the cart. 0 removes the dish completely."""
    async with db.transaction() as tx:
        await _lock_user(tx, user)
        lines = [row for row in await _cart_rows(tx, user) if row["id"] == dish_id]
        if not lines:
            raise AppError("NOT_IN_CART", f"{dish_id} is not in the cart.", 404)
        if quantity == 0:
            await tx.execute("DELETE FROM cart_items WHERE user_id = $1 AND dish_id = $2", user.id, dish_id)
        else:
            _require_quantity(quantity + sum(line["quantity"] for line in lines if line["added_by"]))
            await tx.execute(
                """INSERT INTO cart_items (user_id, dish_id, quantity) VALUES ($1, $2, $3)
                   ON CONFLICT (user_id, dish_id, added_by) DO UPDATE SET quantity = $3""",
                user.id, dish_id, quantity)
        return _cart_view(user, await _cart_rows(tx, user))


# ---------- preview and place ----------
def _cart_hash(user: User, rows) -> str:
    """Fingerprint of exactly what the user was shown. Any later change makes it different."""
    lines = sorted([row["id"], row["added_by"], row["quantity"], row["price"]] for row in rows)
    return hashlib.sha256(json.dumps([user.address, lines]).encode()).hexdigest()


def _second_confirmation_reasons(user: User, total: int) -> list[str]:
    """Why this total needs the user to be asked a second time. Empty = one "yes" is enough."""
    reasons = []
    if total > HIGH_VALUE_LIMIT:
        reasons.append(f"the total {rupees(total)} is above {rupees(HIGH_VALUE_LIMIT)}")
    if total > user.budget:
        reasons.append(f"the total {rupees(total)} is above the budget of {rupees(user.budget)}")
    return reasons


async def _create_confirmation(tx, user: User, cart_hash: str, stage: int) -> dict:
    confirmation_id = f"cnf_{secrets.token_urlsafe(12)}"
    expires_at = datetime.now(UTC) + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
    await tx.execute(
        "INSERT INTO confirmations (id, user_id, cart_hash, stage, expires_at) VALUES ($1, $2, $3, $4, $5)",
        confirmation_id, user.id, cart_hash, stage, expires_at)
    return {"confirmation_id": confirmation_id, "expires_at": expires_at.isoformat()}


async def preview_order(user: User, avoid_allergens: list[str] | None = None, diet: str | None = None) -> Preview:
    async with db.transaction() as tx:
        await _lock_user(tx, user)
        rows = await _cart_rows(tx, user)
        if not rows:
            raise AppError("CART_EMPTY", "The cart is empty. Add a dish first.", 409)
        rules = rules_for(user, diet, avoid_allergens)
        for row in rows:
            _require_orderable(row, user, rules)
        cart = _cart_view(user, rows)
        reasons = _second_confirmation_reasons(user, cart.total)
        next_step = "Show this preview and wait for the user to say yes. Only then call place_order with confirmation_id."
        if reasons:
            next_step = (f"Show this preview and point out that {' and '.join(reasons)}. The user must agree twice: "
                         "place_order will answer once with SECOND_CONFIRMATION_REQUIRED.")
        return Preview(
            **await _create_confirmation(tx, user, _cart_hash(user, rows), stage=1), **cart.model_dump(),
            address=user.address, requires_second_confirmation=bool(reasons), second_confirmation_reasons=reasons,
            next_step=next_step)


async def place_order(user: User, confirmation_id: str) -> Order:
    order_id, second = await _use_confirmation(user, confirmation_id)
    if second:
        # Raised here, after the commit: raising inside would roll back the new confirmation.
        raise AppError(
            "SECOND_CONFIRMATION_REQUIRED",
            f"Order NOT placed, because {' and '.join(second['reasons'])}. Ask the user again. "
            "If they agree, call place_order with the new confirmation_id.", 409, **second)
    schedule_order(order_id)
    return await track_order(user, order_id)


async def _use_confirmation(user: User, confirmation_id: str) -> tuple[str | None, dict | None]:
    """The only code that creates orders. Returns (order id, None) or (None, second confirmation)."""
    async with db.transaction() as tx:
        await _lock_user(tx, user)
        confirmation = await tx.fetchrow(
            "SELECT * FROM confirmations WHERE id = $1 AND user_id = $2 FOR UPDATE", confirmation_id, user.id)
        if confirmation is None:
            raise AppError("INVALID_CONFIRMATION", "Unknown confirmation id. Call preview_order first.", 409)
        if confirmation["used_at"]:
            raise AppError("CONFIRMATION_USED", "This confirmation was already used. Call preview_order again.", 409,
                           order_id=confirmation["order_id"])
        if confirmation["expires_at"] <= datetime.now(UTC):
            raise AppError("CONFIRMATION_EXPIRED", "This confirmation expired. Call preview_order again.", 409)
        rows = await _cart_rows(tx, user)
        if not rows:
            raise AppError("CART_EMPTY", "The cart is empty.", 409)
        if _cart_hash(user, rows) != confirmation["cart_hash"]:
            raise AppError("CART_CHANGED", "The cart or address changed after the preview. Call preview_order again.", 409)
        # The world may have changed since the preview: check opening, diet and allergens again.
        for row in rows:
            _require_orderable(row, user, rules_for(user))

        cart = _cart_view(user, rows)
        reasons = _second_confirmation_reasons(user, cart.total)
        if reasons and confirmation["stage"] == 1:
            await tx.execute("UPDATE confirmations SET used_at = now() WHERE id = $1", confirmation_id)
            second = await _create_confirmation(tx, user, confirmation["cart_hash"], stage=2)
            return None, {**second, "total": cart.total, "reasons": reasons}

        order_id = f"ord_{secrets.token_hex(8)}"
        placed_at = await tx.fetchval(
            """INSERT INTO orders (id, user_id, restaurant_id, status, total, eta_minutes, address)
               VALUES ($1, $2, $3, 'PLACED', $4, $5, $6) RETURNING placed_at""",
            order_id, user.id, cart.restaurant.restaurant_id, cart.total, cart.eta_minutes, user.address)
        await tx.executemany(
            """INSERT INTO order_items (order_id, dish_id, added_by, name, unit_price, quantity)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            [(order_id, i.dish_id, i.added_by, i.name, i.unit_price, i.quantity) for i in cart.items])
        await tx.execute("INSERT INTO order_events (order_id, status, at) VALUES ($1, 'PLACED', $2)", order_id, placed_at)
        await tx.execute("UPDATE confirmations SET used_at = now(), order_id = $2 WHERE id = $1",
                         confirmation_id, order_id)
        await tx.execute("DELETE FROM cart_items WHERE user_id = $1", user.id)
        return order_id, None


# ---------- orders ----------
async def track_order(user: User, order_id: str | None = None) -> Order:
    """One order of this user, or the latest one. Someone else's order looks like it does not exist."""
    rows = await db.fetch(
        """SELECT id FROM orders WHERE user_id = $1 AND ($2::text IS NULL OR id = $2)
           ORDER BY placed_at DESC LIMIT 1""", user.id, order_id)
    if not rows:
        raise AppError("ORDER_NOT_FOUND", f"You have no order {order_id}." if order_id else "You have no orders yet.", 404)
    await advance_order(rows[0]["id"])
    return await _load_order(rows[0]["id"])


async def _load_order(order_id: str) -> Order:
    order = (await db.fetch(
        "SELECT o.*, r.name AS r_name FROM orders o JOIN restaurants r ON r.id = o.restaurant_id WHERE o.id = $1",
        order_id))[0]
    items = await db.fetch(
        """SELECT dish_id, name, quantity, unit_price, added_by FROM order_items
           WHERE order_id = $1 ORDER BY dish_id""", order_id)
    events = await db.fetch("SELECT status, at FROM order_events WHERE order_id = $1 ORDER BY at", order_id)
    return Order(
        order_id=order["id"], status=order["status"],
        restaurant=RestaurantRef(restaurant_id=order["restaurant_id"], name=order["r_name"]),
        items=[OrderItem(**item) for item in items], total=order["total"], eta_minutes=order["eta_minutes"],
        address=order["address"], placed_at=order["placed_at"].isoformat(),
        history=[OrderEvent(status=event["status"], at=event["at"].isoformat()) for event in events],
        can_cancel=order["status"] in ("PLACED", "ACCEPTED"),
    )


async def list_orders(user: User) -> list[Order]:
    rows = await db.fetch("SELECT id FROM orders WHERE user_id = $1 ORDER BY placed_at DESC LIMIT 20", user.id)
    return [await track_order(user, row["id"]) for row in rows]


async def cancel_order(user: User, order_id: str) -> Order:
    before = await track_order(user, order_id)  # fails for someone else's order
    async with db.transaction() as tx:
        cancelled = await tx.fetchval(
            """UPDATE orders SET status = 'CANCELLED'
               WHERE id = $1 AND user_id = $2 AND status IN ('PLACED', 'ACCEPTED') RETURNING id""", order_id, user.id)
        if not cancelled:
            raise AppError("CANNOT_CANCEL", f"Order is {before.status} and can no longer be cancelled.", 409)
        await tx.execute("INSERT INTO order_events (order_id, status, at) VALUES ($1, 'CANCELLED', now())", order_id)
    publish(user.id, "order_status", {"order_id": order_id, "status": "CANCELLED"})
    return await _load_order(order_id)


async def get_usual_order(user: User, restaurant: str | None = None) -> UsualOrder:
    """Preference memory: what this user orders most, optionally at one restaurant."""
    rows = await db.fetch(
        """SELECT d.*, r.name AS r_name, count(*)::int AS times, round(avg(i.quantity))::int AS typical_quantity
           FROM order_items i
           JOIN orders o ON o.id = i.order_id AND o.status <> 'CANCELLED'
           JOIN dishes d ON d.id = i.dish_id
           JOIN restaurants r ON r.id = d.restaurant_id
           WHERE o.user_id = $1 AND i.added_by = '' AND r.city = $2
             AND ($3::text IS NULL OR lower(r.name) LIKE '%' || lower($3) || '%')
           GROUP BY d.id, r.id ORDER BY times DESC, max(o.placed_at) DESC""", user.id, user.city, restaurant)
    # Skip anything the current profile forbids: the user may have gained an allergy since.
    safe = [row for row in rows if not check_dish(row, rules_for(user))]
    if not safe:
        return UsualOrder(found=False)
    top = safe[0]
    return UsualOrder(
        found=True, restaurant=RestaurantRef(restaurant_id=top["restaurant_id"], name=top["r_name"]),
        dishes=[UsualDish(dish_id=row["id"], name=row["name"], price=row["price"], times_ordered=row["times"],
                          typical_quantity=row["typical_quantity"])
                for row in safe if row["restaurant_id"] == top["restaurant_id"]][:3])
