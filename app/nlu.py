"""What the code itself understands from a message, without any LLM.

Safety-critical facts (allergens, diet, limits, "yes") are read here, so a model that forgets or
misreads them cannot cause a wrong order. English and Hinglish.
"""
import re
from dataclasses import dataclass, field

from .guardrails import TRACKED_ALLERGENS, normalise_allergens
from .taxonomy import FOOD_WORDS, correct_spelling, tokenise


@dataclass
class Heard:
    allergens: list[str] = field(default_factory=list)
    diet: str | None = None
    diet_is_personal: bool = False  # True for "I am vegetarian" (remember it), False for "a veg pizza"
    max_total: int | None = None
    no_limit: bool = False
    max_eta: int | None = None
    fast: bool = False
    spice: str | None = None  # "hot" or "mild"
    quantity: int | None = None
    dish_type: str | None = None
    cuisine: str | None = None
    restaurant: str | None = None
    food_words: list[str] = field(default_factory=list)
    unknown_dish: str | None = None  # "uthappa": probably a dish, but not one that Twiggy has

    def has_signal(self) -> bool:
        """Does the message say anything about which food is wanted?"""
        return bool(self.food_words or self.dish_type or self.cuisine or self.restaurant or self.spice
                    or self.max_total or self.max_eta or self.diet or self.allergens)


NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "couple": 2, "ek": 1, "teen": 3, "char": 4, "chaar": 4, "paanch": 5,
}

# ---------- allergens ----------
_ALLERGEN = "(?:" + "|".join([
    *(allergen.replace("_", "[ _-]") for allergen in TRACKED_ALLERGENS),
    "nut", "groundnut", "moongfali", "cashew", "kaju", "almond", "walnut", "milk", "lactose", "doodh", "soya",
    "wheat", "maida", "prawn", "shrimp", "crab", "seafood", "fish", "anda", "sesame", "mustard",
]) + ")s?"
_ALLERGEN_LIST = rf"{_ALLERGEN}(?:(?:\s*,\s*|\s+)(?:(?:and|or|aur|ya|no|&)\s+)?{_ALLERGEN})*"
_ANY_WORD = r"(?:tree nuts?|\w+)"
_ALLERGEN_PATTERNS = [
    # "no peanuts", "without dairy or eggs"
    rf"\b(?:no|without|avoid|bina|skip|can'?t (?:have|eat)|cannot (?:have|eat)|don'?t eat)\s+(?:any\s+)?({_ALLERGEN_LIST})\b",
    # "gluten free", "peanut allergy", "dairy nahi"
    rf"\b({_ALLERGEN_LIST})(?:\s*-?\s*free|\s+(?:allergy|intoleran\w+|se allergy|nahi|nahin|mat|ke bina))\b",
    # After "allergic to" any word counts, also ones we have no data for ("kiwi").
    rf"\b(?:allergic to|allergy to|allergy of|intolerant to)\s+"
    rf"({_ANY_WORD}(?:(?:\s*,\s*|\s+)(?:and|or)\s+{_ANY_WORD}|\s*,\s*{_ANY_WORD})*)",
]


def _hear_allergens(text: str) -> tuple[list[str], str]:
    """Returns the allergens and the text without them, so "no eggs" is not heard as wanting egg."""
    found: list[str] = []

    def collect(match: re.Match) -> str:
        for word in re.split(r"\s*,\s*|\s+(?:and|or|aur|ya|no|&)\s+", match[1]):
            found.append(re.sub(r"^(?:and|or|no)\s+", "", word))
        return " "

    for pattern in _ALLERGEN_PATTERNS:
        text = re.sub(pattern, collect, text)
    if re.search(r"\beggless\b", text):
        found.append("egg")
    if re.search(r"\bvegan\b", text):
        found += ["dairy", "egg"]
    return normalise_allergens(found), text


# ---------- limits ----------
_PRICE_PATTERNS = [
    r"\b(?:under|below|less than|within|upto|up to|max(?:imum)?|at most|not more than|budget(?: is| of)?)"
    r"\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})(?!\d)(?!\s*-?\s*(?:min|hour|hr))(?:\s*(?:rs|rupees|rupaye|bucks))?",
    r"(?:₹|\brs\.?)?\s*\b(\d{2,6})\s*(?:rs|rupees|rupaye)?\s*(?:ke andar|se kam|ke neeche|tak)\b",
]
_ETA_PATTERN = r"(?:\b(?:in|within|under|arrives in)\s+)?(\d{1,3})\s*-?\s*min(?:ute)?s?\b(?:\s*(?:mein|me|ke andar))?"
_RESTAURANT_PATTERN = (r"\bfrom ([a-z][a-z' ]*?(?: \d{1,3})?)"
                       r"(?=\s*(?:[,.!?]|$|\b(?:under|below|within|for|please|whatever|in \d)\b))")
_DISH_TYPE_WORDS = [
    ("dessert", r"\b(?:desserts?|sweets?|meetha|mithai)\b"),
    ("light", r"\b(?:light|halka|healthy)\b"),
    ("breakfast", r"\b(?:breakfast|nashta)\b"),
    ("chinese", r"\bchinese\b"),
    ("snack", r"\bsnacks?\b"),
    ("main", r"\b(?:lunch|dinner|meal|khana(?! hai| h\b))\b"),  # "khana hai" is "want to eat"
]


def hear(message: str) -> Heard:
    """Reads everything we care about from one message."""
    text = re.sub(r"\s+", " ", f" {message.lower().replace('’', chr(39))} ")
    heard = Heard()

    def has(pattern: str) -> bool:
        return re.search(pattern, text) is not None

    def take(pattern: str) -> re.Match | None:
        """Finds a pattern and removes it from the text, so it cannot be understood twice."""
        nonlocal text
        match = re.search(pattern, text)
        if match:
            text = text.replace(match[0], " ", 1)
        return match

    heard.allergens, text = _hear_allergens(text)

    # Restaurant names contain food words ("Dosa Junction 7"), so they are taken out early.
    restaurant = take(_RESTAURANT_PATTERN)
    heard.restaurant = restaurant[1].strip() if restaurant else None

    heard.diet_is_personal = has(
        r"\b(?:i am|i'm|im|i eat|main|mai|hum|we are|we're)\b[^.,]*\b(?:veg|vegetarian|vegan|jain|eggetarian|shakahari)\b"
    ) and not has(r"\bnon[- ]?veg")
    take(r"\bnon[- ]?veg(?:etarian)?\b")
    if has(r"\bjain\b"):
        heard.diet = "jain"
    elif has(r"\b(?:pure veg|vegetarian|vegan|veg|shakahari)\b"):
        heard.diet = "veg"
    elif has(r"\beggetarian\b"):
        heard.diet = "eggetarian"

    eta = take(_ETA_PATTERN)
    if eta:
        heard.max_eta = int(eta[1]) or None
    elif take(r"\bhalf an hour\b|\baadhe ghante\b"):
        heard.max_eta = 30
    elif take(r"\b(?:an|1|one) hour\b"):
        heard.max_eta = 60

    for pattern in _PRICE_PATTERNS:
        price = None if heard.max_total else take(pattern)
        if price:
            heard.max_total = int(price[1]) or None
    heard.no_limit = has(r"\b(?:no|ignore|forget|remove)(?: the| my)? (?:budget|limit|price limit)\b")

    if has(r"\b(?:less|not (?:too |so )?|non[- ]?|no|kam)\s*(?:spicy|spice|teekha|tikha|hot)\b|\bmild(?:er)?\b"):
        heard.spice = "mild"
    elif has(r"\b(?:spicy|spicier|teekha|tikha|chatpata|fiery)\b"):
        heard.spice = "hot"
    heard.dish_type = next((kind for kind, pattern in _DISH_TYPE_WORDS if has(pattern)), None)
    cuisine = re.search(r"\b(south indian|north indian|street food|seafood)\b", text)
    heard.cuisine = cuisine[1] if cuisine else None
    heard.fast = has(r"\b(?:quick(?:ly)?|fast|asap|jaldi|hurry|soon)\b")

    # "do" is Hindi for 2 but an English verb, so it only counts in "do kar do" and "do plate".
    number = re.search(r"\b(\d{1,2}|" + "|".join(NUMBER_WORDS) + r")\b", text)
    if has(r"\bdo (?:kar ?do|kardo|plates?)\b|\bdouble\b"):
        heard.quantity = 2
    elif number:
        heard.quantity = NUMBER_WORDS.get(number[1]) or int(number[1]) or None
    words = [correct_spelling(word) if word not in _COMMON_WORDS else word for word in tokenise(text)]
    heard.food_words = list(dict.fromkeys(word for word in words if word in FOOD_WORDS))
    if not (heard.food_words or heard.dish_type or heard.cuisine or heard.restaurant or has(_ANYTHING)):
        rest = [word for word in words if word not in _COMMON_WORDS and not word.isdigit() and len(word) > 2]
        if 1 <= len(rest) <= 3:
            heard.unknown_dish = " ".join(rest)
    return heard


# "Anything is fine", as opposed to naming a dish.
_ANYTHING = r"\b(?:something|anything|kuchh?|surprise|whatever)\b"
# Words that are never the name of a dish. What is left of a message may be a dish we do not have.
_COMMON_WORDS = set(
    "the and for with from this that these those there here some any all not but too very also just only more less "
    "you your can could would will should shall may might have has had does did done are was were been being "
    "what which who when where why how want need like love get got give gimme bring send make made take put add "
    "added order ordered ordering buy eat eating please kindly thank thanks hello hey sorry okay yes yeah yep nope now today "
    "tonight later again still really quite item dish food plate piece portion serving menu cart card list "
    "restaurant place price rate cost cheap cheaper budget limit rupee under below above within max best good "
    "nice tasty great delicious yummy hungry hunger new old other another different else one two three four five six "
    "seven eight nine ten couple double extra suggest suggestion recommend recommendation show tell see find search look "
    "option choice available start stop cancel remove delete drop clear empty change swap replace instead "
    "checkout check out quick quickly fast asap soon hurry spicy spicier spice mild milder hot sweet light "
    "healthy veg vegetarian vegan jain eggetarian nonveg non pure minute min hour delivery deliver delivered time "
    "friend family office home party people person kid mother father wife husband brother sister guest our their him her them "
    "dinner lunch breakfast snack dessert meal first second third last usual same know think feel feeling "
    "mood about into over off going come coming am i im ive id lets let don dont doesn isn cant won it its me my we us "
    # Hinglish
    "mujhe mujhko hume humein hum humne main mai mein maine mera meri mere apna aap aapke tum tumhare kya kyu kyun "
    "kaun kaunsa kab kaise kitna kitne hai hain tha thi the hoga chahiye chaiye khana khani khane khaana kha pina "
    "aur bhi nahi nahin mat karo kar karna karoge kardo kijiye dijiye dena dedo mangwao mangao mangana dala daal dalo dikhao "
    "batao bata hatao hata sab saara wala wali wale abhi jaldi yaar bhai bhaiya jee acha accha achha theek thik "
    "teekha tikha chatpata halka kam zyada jyada sasta liye wapas naya paisa rupaye toh lekin phir ek teen char".split())


# ---------- yes and no ----------
_YES = set("yes yep yeah yup haan han haa ok okay sure confirm confirmed proceed".split())
_YES_PHRASE = (r"(?:please )?(?:go ahead|place (?:it|order|the order|my order)|order it|do it|kar do|order kar do"
               r"|book it)\b")
_YES_FILLER = set(
    "please order it the my place go ahead do now kar karo ji bhai thanks thank you book this that looks good "
    "theek hai perfect great".split())


def _plain_words(message: str) -> list[str]:
    return re.sub(r"[^a-z' ]+", " ", message.lower()).split()


def is_yes(message: str) -> bool:
    """True only when the whole message is an approval. "yes" and "haan kar do" count;
    "yes but make it two" and "don't order it" do not, because they contain other words."""
    words = _plain_words(message)
    if not words or re.search(r"\d", message) or not set(words) <= _YES | _YES_FILLER:
        return False
    return bool(_YES & set(words)) or re.match(_YES_PHRASE, " ".join(words)) is not None


def is_explicit_order(message: str) -> bool:
    """A yes that names the action, for turns where a bare "yes" could answer something else."""
    return is_yes(message) and re.search(r"\b(?:order|place|confirm)", message, re.I) is not None


def accepts_new_cart(message: str) -> bool:
    """"yes please start a new cart", as an answer to that question. Voice input often writes "card"."""
    return is_yes(message) or re.match(
        r"\s*(?:yes|yeah|haan|ok|okay|sure|please|start|new|naya)\b(?!.*\b(?:not?|don'?t|nahi)\b).*\b(?:cart|card)\b",
        message, re.I) is not None


def is_no(message: str) -> bool:
    return len(_plain_words(message)) <= 4 and re.match(
        r"\s*(?:no|nope|nah|nahi|nahin|cancel|stop|wait|not now|don'?t|mat karo|rehne do)\b", message, re.I) is not None


# ---------- ask or act ----------
_REFERS_BACK = r"\b(?:make (?:it|that|them)|double it|swap|replace|remove|another one|one more|kar ?do|hata)\b"
_NOT_ABOUT_FOOD = r"\b(?:track|cancel|status|where|usual|cart|again|last time|suggest|recommend)\b"
_VAGUE_ORDER = r"\b(?:something|anything|food|hungry|order|eat|nice|good|tasty|khana|bhook|kuch|surprise)\b"


def clarifying_question(message: str, heard: Heard, *, cart_empty: bool, has_options: bool,
                        just_asked: bool) -> str | None:
    """The "ask versus act" rule. We ask only when acting would be a pure guess:
      1. the message changes something, but there is nothing to change ("make it two", empty cart)
      2. the message wants food but gives no clue which ("something nice")
    Otherwise we act, because filling a cart is reversible and ordering still needs a yes.
    """
    if just_asked:  # one question is enough, then we make a suggestion
        return None
    if not cart_empty or has_options or heard.has_signal():
        return None
    if re.search(_REFERS_BACK, message, re.I):
        return "Your cart is empty, so I have nothing to change yet. Which dish would you like?"
    if heard.unknown_dish:  # a dish was named, so asking which one would be odd
        return None
    if re.search(_VAGUE_ORDER, message, re.I) and not re.search(_NOT_ABOUT_FOOD, message, re.I):
        return ("Happy to help! What are you in the mood for: a full meal like biryani or curry, something light, "
                "a snack, or a dessert?")
    return None


def is_hinglish(message: str) -> bool:
    return re.search(
        r"\b(?:mujhe|chahiye|kuch|haan|nahi|nahin|karo|kar ?do|mangwao|mangao|teekha|tikha|khana|bhai|hai|mein"
        r"|ke andar|se kam|jaldi|meetha|halka|dikhao|hatao|kahan|aur)\b", message, re.I) is not None
