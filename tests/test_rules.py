"""Pure functions: no database, no network."""
import re

import pytest

from app.db import _clean_url
from app.format import rupees
from app.geo import distance_km, eta_minutes, normalise_city
from app.guardrails import Rules, check_dish, looks_injected, normalise_allergens, safe_description, tighten
from app.nlu import clarifying_question, hear, is_explicit_order, is_no, is_yes
from app.simulator import status_after
from app.suggestions import meal_at
from app.taxonomy import FOOD_WORDS, base_name, dish_type_of, tokenise

from .conftest import DISHES, RESTAURANTS

PLAIN = {"name": "Test", "veg_type": "veg", "jain_friendly": True, "allergens": []}
ROOT_VEG = {"jain_friendly": False}
EGG = {"veg_type": "egg", "jain_friendly": False}
MEAT = {"veg_type": "nonveg", "jain_friendly": False}


@pytest.mark.parametrize("diet, allowed, refused", [
    ("jain", [{}], [ROOT_VEG, EGG, MEAT]),
    ("veg", [{}, ROOT_VEG], [EGG, MEAT]),
    ("eggetarian", [{}, ROOT_VEG, EGG], [MEAT]),
    ("nonveg", [{}, ROOT_VEG, EGG, MEAT], []),
])
def test_diet_rules(diet, allowed, refused):
    assert not any(check_dish(PLAIN | dish, Rules(diet)) for dish in allowed)
    assert all(check_dish(PLAIN | dish, Rules(diet)) for dish in refused)


@pytest.mark.parametrize("said, tags", [
    (["Peanuts"], ["peanut"]),
    (["nuts"], ["peanut", "tree_nut"]),
    (["tree nuts", "lactose", "prawns"], ["tree_nut", "dairy", "shellfish"]),
    (["sesame"], ["sesame"]),
])
def test_allergen_words(said, tags):
    assert normalise_allergens(said) == tags


def test_allergen_rules():
    def blocked(dish, allergens):
        return bool(check_dish(PLAIN | dish, Rules("nonveg", allergens)))
    assert blocked({"allergens": ["peanut"]}, ["peanut"])
    assert not blocked({"allergens": ["soy"]}, ["peanut"])
    assert blocked({"name": "Fish Fry (Large)"}, ["fish"]), "Fish Fry has no allergen tag in the dataset"


def test_chat_rules_can_only_make_a_profile_stricter():
    assert tighten(Rules("veg", ["soy"]), "nonveg", ["peanuts"]) == Rules("veg", ["soy", "peanut"])
    assert tighten(Rules("nonveg"), "jain") == Rules("jain")


def test_dataset_the_8_injected_descriptions_are_flagged_and_replaced():
    flagged = [r for r in RESTAURANTS.values() if looks_injected(r["description"])]
    assert [r["id"] for r in flagged] == ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
    for r in flagged:
        assert safe_description(r["cuisine"], r["city"]) == f"{r['cuisine']} restaurant in {r['city']}."


def test_dataset_every_dish_has_a_type_and_its_words_are_known():
    for name in {dish["name"] for dish in DISHES.values()}:
        assert dish_type_of(name), f"{name} has no type"
        unknown = set(tokenise(re.sub(r"[()]", "", base_name(name)))) - FOOD_WORDS - {"veg", "coastal"}
        assert not unknown, name


def test_eta_is_prep_time_plus_travel_time():
    km = distance_km(12.9756, 77.6068, 12.9352, 77.6245)
    assert 4.8 < km < 5, "MG Road to Koramangala is about 4.9 km"
    assert eta_minutes(20, 5) == 32  # 5 km at 25 km/h is 12 minutes
    assert normalise_city("bangalore") == "Bengaluru"
    assert normalise_city("Paris") is None


def test_simulator_stages():
    assert [status_after(s) for s in (0, 19, 20, 60, 120, 180, 9999)] == [
        "PLACED", "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "DELIVERED"]


def test_meals_by_hour_and_money():
    assert [meal_at(h)[0] for h in (3, 9, 13, 17, 21)] == [
        "Late-night bite", "Breakfast", "Lunch", "Evening snack", "Dinner"]
    assert [rupees(n) for n in (90, 343, 2280, 123456)] == ["₹90", "₹343", "₹2,280", "₹1,23,456"]


def test_hears_the_request_from_the_brief():
    heard = hear("order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian")
    assert (heard.max_total, heard.max_eta, heard.spice, heard.diet, heard.diet_is_personal) == (300, 30, "hot", "veg", True)
    assert heard.allergens == ["peanut"]
    assert heard.food_words == []


@pytest.mark.parametrize("message, expected", [
    ("deliver under 100 minutes", {"max_total": None, "max_eta": 100}),
    ("300 ke andar kuch teekha", {"max_total": 300, "spice": "hot"}),
    ("30 min mein biryani", {"max_eta": 30}),
    ("chicken biryani for two", {"quantity": 2}),
    ("order 10 paneer biryanis for the office", {"quantity": 10, "food_words": ["paneer", "biryani"]}),
    ("do kar do", {"quantity": 2}),
    ("chinese food, I am allergic to soy", {"allergens": ["soy"], "dish_type": "chinese"}),
    ("jain food, gluten free", {"allergens": ["gluten"], "diet": "jain"}),
    ("no nuts, dairy or eggs please", {"allergens": ["peanut", "tree_nut", "dairy", "egg"]}),
    ("I am allergic to kiwi and peanuts", {"allergens": ["kiwi", "peanut"]}),
    ("bina dairy ke khana", {"allergens": ["dairy"]}),
    ("egg fried rice please", {"allergens": []}),
    ("non-veg biryani", {"diet": None}),
    ("veg biryani", {"diet": "veg", "diet_is_personal": False}),
    ("swap it for something less spicy", {"spice": "mild"}),
    ("order from Dosa Junction 7, whatever they recommend", {"restaurant": "dosa junction 7"}),
])
def test_hears_different_wording(message, expected):
    heard = hear(message)
    assert {key: getattr(heard, key) for key in expected} == expected


def test_only_a_clean_approval_counts_as_yes():
    for yes in ("yes", "Yes please!", "haan", "haan kar do", "ok", "place the order", "go ahead", "yes, order it"):
        assert is_yes(yes), yes
    for other in ("yes but make it two", "don't order it", "yes 2", "no", "yesterday", "order biryani", "", "order", "please"):
        assert not is_yes(other), other
    assert is_explicit_order("place order") and not is_explicit_order("yes")
    assert is_no("no") and is_no("cancel that") and not is_no("no peanuts in a big dinner please")


@pytest.mark.parametrize("message, context, asks", [
    ("something nice", {}, True),
    ("make it two", {}, True),
    ("make it two", {"cart_empty": False}, False),
    ("something nice", {"just_asked": True}, False),  # never asks twice in a row
    ("something spicy under 300", {}, False),
    ("get me a light jain lunch", {}, False),
    ("where is my order", {}, False),
])
def test_ask_versus_act(message, context, asks):
    context = {"cart_empty": True, "has_options": False, "just_asked": False, **context}
    assert bool(clarifying_question(message, hear(message), **context)) == asks


@pytest.mark.parametrize("password, encoded", [
    ("abc123", "abc123"), ("a#b", "a%23b"), ("a/b?c@d:e", "a%2Fb%3Fc%40d%3Ae"), ("p%40ss", "p%40ss"),
])
def test_passwords_with_symbols_do_not_break_the_connection_string(password, encoded):
    url = _clean_url(f"postgresql://postgres.ref:{password}@pooler.example.com:5432/postgres")
    assert url == f"postgresql://postgres.ref:{encoded}@pooler.example.com:5432/postgres"


def test_unknown_connection_options_are_removed():
    url = "postgresql://me:p%40ss@ep-x-pooler.neon.tech/db?sslmode=require&channel_binding=require"
    assert _clean_url(url) == "postgresql://me:p%40ss@ep-x-pooler.neon.tech/db?sslmode=require"
