"""Words about food. The dataset has a cuisine per restaurant but nothing per dish, while people
ask for "a dessert", "a light lunch" or "Chinese food". So dishes are grouped here by their name."""
import re
from difflib import get_close_matches
from typing import Literal

DishType = Literal["main", "light", "snack", "breakfast", "dessert", "biryani", "chinese", "side"]

_PATTERNS: dict[str, str] = {
    "biryani": r"biryani",
    "dessert": r"gulab jamun|rasmalai|fruit custard|brownie|chikki",
    "chinese": r"schezwan|hakka|manchurian|chilli paneer|kung pao|egg fried rice",
    "light": r"salad|sprouts|khichdi|idli|bowl|upma",
    "snack": r"puri|vada|dabeli|pav|chaat|kathi roll",
    "breakfast": r"idli|dosa|upma|medu vada|paratha",
    "side": r"jeera rice|lemon rice|fish fry",
    "main": r"biryani|butter masala|kadai paneer|dal makhani|butter chicken|chettinad|rogan josh|curry"
            r"|crab masala|thali|dosa|khichdi|bhature|paratha|fried rice|noodles|manchurian|kung pao"
            r"|chilli paneer|idli",
}

# Every word that identifies a dish in the dataset, singular. A test keeps this in sync.
FOOD_WORDS = set(
    "aloo paratha bhel puri butter chicken chettinad kathi roll chilli paneer chocolate brownie chole bhature "
    "crab masala dabeli dal makhani egg biryani fried rice fish fry fruit custard grilled bowl gulab jamun "
    "hyderabadi idli sambar jeera kadai kung pao lemon dosa medu vada millet khichdi mutton mysore tikka salad "
    "pani pav bhaji peanut chikki prawn curry quinoa rasmalai rava upma rogan josh schezwan sprout chaat dum "
    "hakka noodle manchurian thali".split()
)


_OTHER_SPELLINGS = {"idly": "idli", "dosai": "dosa"}


def correct_spelling(word: str) -> str:
    """"sambhar" -> "sambar", "briyani" -> "biryani". A word that is not close to any food word stays as it is."""
    if word in FOOD_WORDS or len(word) < 4:
        return word
    return _OTHER_SPELLINGS.get(word) or next(iter(get_close_matches(word, sorted(FOOD_WORDS), 1, 0.8)), word)


def is_dish_type(name: str, dish_type: str) -> bool:
    return re.search(_PATTERNS[dish_type], name, re.I) is not None


def dish_type_of(name: str) -> str | None:
    return next((kind for kind in _PATTERNS if is_dish_type(name, kind)), None)


def base_name(name: str) -> str:
    """"Paneer Biryani (Large)" -> "Paneer Biryani"."""
    return re.sub(r" \((Combo|Large|Regular|Special)\)$", "", name)


def tokenise(text: str) -> list[str]:
    """Lower-case words without punctuation and plural s: "Hakka Noodles!" -> ["hakka", "noodle"]."""
    words = re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split()
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]
