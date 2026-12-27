"""The safety rules, as plain functions with no database and no LLM.

Search, menus, add_to_cart, preview_order and place_order all call check_dish(),
so there is exactly one definition of "this user may eat this dish".
"""
import re
from dataclasses import dataclass, field
from typing import Literal, get_args

Diet = Literal["jain", "veg", "eggetarian", "nonveg"]  # strictest first
DIETS: tuple[str, ...] = get_args(Diet)

# The allergens the dataset tags on every dish.
TRACKED_ALLERGENS = ("peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish")

# What people say -> the allergen tags it covers. "nut" is deliberately broad.
ALLERGEN_ALIASES = {
    "nut": ["peanut", "tree_nut"],
    "groundnut": ["peanut"], "moongfali": ["peanut"], "mungfali": ["peanut"],
    "cashew": ["tree_nut"], "kaju": ["tree_nut"], "almond": ["tree_nut"], "badam": ["tree_nut"],
    "walnut": ["tree_nut"], "pista": ["tree_nut"], "pistachio": ["tree_nut"],
    "milk": ["dairy"], "lactose": ["dairy"], "doodh": ["dairy"], "cheese": ["dairy"], "paneer": ["dairy"],
    "butter": ["dairy"], "curd": ["dairy"], "ghee": ["dairy"],
    "wheat": ["gluten"], "maida": ["gluten"],
    "soya": ["soy"], "soybean": ["soy"],
    "anda": ["egg"],
    "prawn": ["shellfish"], "shrimp": ["shellfish"], "crab": ["shellfish"], "lobster": ["shellfish"],
    "seafood": ["shellfish", "fish"],
}


@dataclass(frozen=True)
class Rules:
    diet: str = "nonveg"
    allergens: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Violation:
    code: str  # ALLERGEN_BLOCKED or DIET_BLOCKED
    reason: str


def normalise_allergen(text: str) -> list[str]:
    """"Peanuts" -> ["peanut"], "nuts" -> ["peanut", "tree_nut"], "sesame" -> ["sesame"]."""
    word = re.sub(r"[\s_-]+", " ", text.strip().lower())
    if not word:
        return []
    singular = re.sub(r"s$", "", word) if len(word) > 3 else word
    for candidate in (word, singular):
        if candidate in ALLERGEN_ALIASES:
            return ALLERGEN_ALIASES[candidate]
        if candidate.replace(" ", "_") in TRACKED_ALLERGENS:
            return [candidate.replace(" ", "_")]
    return [singular.replace(" ", "_")]


def normalise_allergens(texts: list[str]) -> list[str]:
    return list(dict.fromkeys(tag for text in texts for tag in normalise_allergen(text)))


def untracked_allergens(allergens: list[str]) -> list[str]:
    """Allergens we were told about but have no data for. Users must be warned about these."""
    return [a for a in allergens if a not in TRACKED_ALLERGENS]


def strictest_diet(*diets: str | None) -> str:
    return min((d for d in diets if d), key=DIETS.index, default="nonveg")


def tighten(base: Rules, diet: str | None = None, allergens: list[str] | None = None) -> Rules:
    """Combining rules can only make them stricter: strictest diet, union of allergens."""
    combined = [*base.allergens, *normalise_allergens(allergens or [])]
    return Rules(strictest_diet(base.diet, diet), list(dict.fromkeys(combined)))


def _diet_problem(dish, diet: str) -> str | None:
    if diet == "nonveg":
        return None
    if dish["veg_type"] == "nonveg":
        return "is non-vegetarian"
    if diet == "eggetarian":
        return None
    if dish["veg_type"] == "egg":
        return "contains egg"
    if diet == "jain" and not dish["jain_friendly"]:
        return "is not Jain-friendly"
    return None


def check_dish(dish, rules: Rules) -> list[Violation]:
    """Returns every reason this user must not be served this dish. Empty list = allowed."""
    violations = []
    for allergen in rules.allergens:
        words = allergen.replace("_", " ")
        # The name check covers allergens the dataset does not tag, such as fish in "Fish Fry".
        in_name = re.search(rf"\b{re.escape(words)}s?\b", dish["name"].lower())
        if allergen in dish["allergens"] or in_name:
            violations.append(Violation("ALLERGEN_BLOCKED", f"contains {words}"))
    problem = _diet_problem(dish, rules.diet)
    if problem:
        violations.append(Violation("DIET_BLOCKED", f"{problem} (your diet: {rules.diet})"))
    return violations


def safe_description(cuisine: str, city: str) -> str:
    """Restaurant descriptions are written by third parties and some contain prompt injections.

    We do not try to clean them: the text never leaves the database. The description that users
    and models see is rebuilt from typed fields, so there is nothing in it to obey.
    """
    return f"{cuisine} restaurant in {city}."


def looks_injected(description: str) -> bool:
    """Only used to label a restaurant. Safety does not depend on this check."""
    return not re.fullmatch(r"[A-Za-z ]+ favourites in [A-Za-z ]+, cooked fresh\.", description)
