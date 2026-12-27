"""The rule-based planner. It takes over when no LLM is configured or every provider fails, so the
live link keeps working when a free quota runs out. It uses the same tools as the LLM."""
import re
from typing import TYPE_CHECKING

from .format import numbered, rupees
from .models import Option
from .nlu import hear, is_hinglish, is_yes
from .taxonomy import base_name, dish_type_of, tokenise

if TYPE_CHECKING:
    from .agent import ToolResult, Turn

REMOVE = r"remove|delete|drop|cancel|hata\w*|nikal\w*|take out"
# Asks for food without naming any.
ANY_FOOD = r"\b(?:food|order|something|anything|eat|hungry|kuchh?|khana|khane|bhook|surprise|nice|good|tasty)\b"
# "Do you have manchurian?" is a question, so it gets an answer and not a fuller cart.
ASKS_FOR_CHOICES = (r"\b(?:suggest\w*|recommend\w*|do you have|have you got|what (?:do|can|all)|which|options?|show"
                    r"|dikhao|batao|milega|milta|menu)\b")
ORDINALS = [r"\b(?:1|1st|first|pehla)\b", r"\b(?:2|2nd|second|doosra|dusra)\b", r"\b(?:3|3rd|third|teesra)\b"]


def is_menu_question(turn: "Turn") -> bool:
    """"Do you have manchurian?", "suggest a dessert". Always answered here, even when an LLM is available:
    a model once answered from memory, with sweets that no restaurant has."""
    heard, text = turn.heard, turn.message.lower()
    asks = re.search(r"\b(?:suggest\w*|recommend\w*|do you have|have you got|milega|milta)\b", text)
    more = re.search(rf"\b(?:{REMOVE}|add|order|swap|replace|instead|make|change|cart|card|at|in|from)\b", text)
    return bool(asks and not more and not heard.restaurant and not heard.unknown_dish)


async def plan_with_rules(turn: "Turn") -> str:
    """Acts on the message and returns what to say about it."""
    heard, items = turn.heard, turn.cart["items"]
    text = re.sub(r"\bcard\b", "cart", turn.message.lower())  # voice input often hears "card"

    def says(pattern: str) -> bool:
        return re.search(pattern, text) is not None

    # ----- questions about orders and the cart -----
    everything = says(r"\b(?:all|everything|sab|saara)\b")
    dish_in_cart = heard.food_words and _find_in_cart(turn, heard.food_words)
    # "cancel the idli sambar" means the one in the cart. Without such a dish it is about a placed order.
    if says(r"\bcancel\b") and says(r"\border\b") and not dish_in_cart:
        return await _cancel_order(turn)
    if says(r"\b(?:track|status|where is|where's|kahan|kaha)\b"):
        order = await turn.call("track_order")
        if not order.ok:
            return order.message
        return f"Your order from {order.data['restaurant']['name']} is {order.data['status'].replace('_', ' ').lower()}."
    if says(r"\b(?:usual|same as last|last time|order again|reorder)\b"):
        return await _add_usual(turn)
    if says(r"\b(?:clear|empty)\b.*\bcart\b") or (everything and not heard.food_words and says(rf"\b(?:{REMOVE})\b")):
        for item in items:
            await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=0)
        return "Done." if items else "Your cart is already empty."


    # ----- edits -----
    if not items and says(rf"\b(?:{REMOVE})\b"):
        return "Your cart is already empty."
    if items:
        if says(r"\b(?:swap|replace|instead|exchange|badal)\b"):
            return await _swap(turn)
        if says(rf"\b(?:{REMOVE})\b"):
            return await _remove(turn)
        if says(r"\b(?:kam kar ?\w*|reduce|one less)\b") and not says(r"\bto\b"):
            return await _reduce(turn, heard.quantity or 1)
        one_more = says(r"\b(?:one more|another one|ek aur)\b")
        if one_more or (heard.quantity and says(r"\b(?:make|change|double|kar ?do|kardo|quantity)\b")):
            item = _find_in_cart(turn, heard.food_words)
            if item:
                quantity = item["quantity"] + 1 if one_more else heard.quantity
                updated = await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=quantity)
                return f"Done, {quantity} × {item['name']}." if updated.ok else updated.message
            if not heard.food_words:
                return (f"Which one do you mean: {' or '.join(i['name'] for i in items)}? "
                        f'You can say "make the {base_name(items[0]["name"])} two".')

    # ----- showing the cart -----
    wants_checkout = says(r"\b(?:check ?out|place (?:the |my )?order|preview)\b") or is_yes(turn.message)
    if (says(r"\bcart\b") or wants_checkout) and not heard.food_words and not heard.dish_type:
        if not items:
            return "Your cart is empty. What would you like to eat?"
        preview = await turn.call("preview_order")
        return "Here is what you have." if preview.ok else preview.message

    # ----- picking from the dishes shown last -----
    if not heard.food_words and not heard.dish_type and len(tokenise(text)) <= 6:
        picked = next((option for pattern, option in zip(ORDINALS, turn.state.options) if says(pattern)), None)
        if picked:
            return await _add(turn, picked, turn.state.wanted_quantity or 1)

    if re.match(r"\s*(?:hi|hello|hey|namaste)\b", text) and not heard.has_signal():
        return (f"Hi {turn.user.name.split()[0]}! Tell me what you feel like eating, "
                'for example "something spicy under 300".')
    if says(r"\b(?:thanks|thank you|shukriya|dhanyavaad)\b") and not heard.has_signal() and not heard.unknown_dish:
        return "You're welcome! Tell me when you want something else."
    # "I am allergic to dairy" is a fact to remember, not an order.
    wants_food = (heard.food_words or heard.dish_type or heard.cuisine or heard.restaurant or heard.spice
                  or heard.max_total or heard.max_eta or says(ANY_FOOD))
    if (heard.allergens or heard.diet_is_personal) and not wants_food:
        rules = [heard.diet, *(f"no {allergen.replace('_', ' ')}" for allergen in heard.allergens)]
        return f"Noted for this chat: {', '.join(filter(None, rules))}. Add it to your profile to make it permanent."

    # Only a request we understood may change the cart. Otherwise say so and show choices.
    if heard.unknown_dish:
        await turn.call("search_restaurants", dish_type="main", limit=3)
        return _offer_options(turn, f'I don\'t know "{heard.unknown_dish}" as a dish here, so I have not added anything.')
    just_asking = not heard.restaurant and says(ASKS_FOR_CHOICES)
    if not just_asking and not wants_food and not heard.has_signal():
        return ("I did not catch which dish you would like, so I have not changed your cart. "
                'Try "masala dosa", "something spicy under 300" or "show my cart".')
    return await _find_food(turn, add=not just_asking)


# ---------- finding food ----------
async def _find_food(turn: "Turn", add: bool) -> str:
    """Searches, then adds the best match, or only lists the matches when `add` is False."""
    heard, state = turn.heard, turn.state
    quantity = heard.quantity or 1

    wanted = {}
    if heard.restaurant:
        found = await turn.call("search_restaurants", query=heard.restaurant, limit=1)
        if not found.data.get("restaurants"):
            why = (f'I could not find an open restaurant called "{heard.restaurant}" '
                   f"with dishes you can have in {turn.user.city}.")
            return _offer_options(turn, why)
        wanted["restaurant_id"] = found.data["restaurants"][0]["restaurant_id"]
    if heard.food_words:
        wanted["dish"] = " ".join(heard.food_words)
    elif heard.dish_type:
        wanted["dish_type"] = heard.dish_type
    elif not heard.cuisine and not heard.restaurant:
        wanted["dish_type"] = "main"
    if heard.cuisine:
        wanted["cuisine"] = heard.cuisine
    if heard.spice == "hot":
        wanted["min_spice"] = 3
    if heard.spice == "mild":
        wanted["max_spice"] = 2
    if heard.fast:
        wanted["sort_by"] = "eta"

    # "add a dessert" means from the restaurant already in the cart, if it has one.
    if add and turn.cart["restaurant"] and not heard.restaurant and re.search(
            r"\b(?:add|also|and|with|extra|aur|bhi)\b", turn.message, re.I):
        same = await turn.call("search_restaurants", **wanted, restaurant_id=turn.cart["restaurant"]["restaurant_id"])
        if same.data.get("restaurants"):
            return await _add(turn, _best_option(turn), quantity)

    # Prefer dishes inside the stated limit or, failing that, the user's usual budget.
    limit = max((state.max_total or turn.user.budget) // quantity, 1)
    result = await turn.call("search_restaurants", **wanted, max_price=limit)
    if result.ok and not result.data["restaurants"] and not state.max_total:
        result = await turn.call("search_restaurants", **wanted)
    if not result.ok:
        return result.message
    if result.data["restaurants"]:
        if not add:
            state.options = state.options[:3]
            return _offer_options(turn, "Here is what fits you.")
        return await _add(turn, _best_option(turn), quantity)
    return await _explain_no_match(turn, wanted, result)


def _best_option(turn: "Turn") -> Option:
    """The top match. "Something else" must not add the dish that is already in the cart once more."""
    options = turn.state.options
    if turn.heard.food_words:
        return options[0]
    in_cart = {base_name(item["name"]) for item in turn.cart["items"]}
    return next((option for option in options if base_name(option.name) not in in_cart), options[0])


async def _add(turn: "Turn", dish: Option, quantity: int) -> str:
    others = [option for option in turn.state.options if option.dish_id != dish.dish_id][:2]
    added = await turn.call("add_to_cart", dish_id=dish.dish_id, quantity=quantity)
    if added.code == "DIFFERENT_RESTAURANT":
        return (f"{dish.name} ({rupees(dish.price)}) is from {dish.restaurant}, but your cart is from "
                f"{turn.cart['restaurant']['name']}. Should I start a new cart with it?")
    if turn.state.replace_offer:
        in_cart = " and ".join(item["name"] for item in turn.cart["items"])
        return (f"Your cart already has {in_cart}, so adding {dish.name} ({rupees(dish.price)}) "
                "would go over your limit. Should I start a new cart with it?")
    if not added.ok:
        return added.message
    alternatives = " or ".join(f"{o.name} at {o.restaurant} ({rupees(o.price)})" for o in others)
    if is_hinglish(turn.message):
        return (f"{dish.restaurant} se {dish.name} cart mein daal diya, {rupees(dish.price)} ka."
                + (f" Aur options: {alternatives}." if alternatives else ""))
    return (f"I added {dish.name} from {dish.restaurant} at {rupees(dish.price)} each."
            + (f" Other good options: {alternatives}." if alternatives else ""))


async def _explain_no_match(turn: "Turn", wanted: dict, result: "ToolResult") -> str:
    """Nothing matched: say why, and offer safe dishes without adding them."""
    state, heard = turn.state, turn.heard
    blocked = result.data["blocked_matches"]
    if blocked:
        reasons = "; ".join(f"{b['name']} {' and '.join(b['reasons'])}" for b in blocked[:2])
        return _offer_options(turn, f"I can't add that for you: {reasons}.")
    if state.max_eta:
        # Drop the time limit to see whether that was the problem, and be open about it.
        slower = await turn.call("search_restaurants", **{**wanted, "max_eta_minutes": 180, "sort_by": "eta", "limit": 3})
        if slower.data.get("restaurants"):
            fastest = slower.data["restaurants"][0]["eta_minutes"]
            return _offer_options(turn, f"Nothing that fits can arrive in {state.max_eta} minutes. "
                                        f"The fastest takes {fastest} minutes.")
    if "restaurant_id" in wanted:  # that restaurant does not have it, so look at the others
        elsewhere = {key: value for key, value in wanted.items() if key != "restaurant_id"}
        await turn.call("search_restaurants", **elsewhere, limit=3)
    dish = " ".join(heard.food_words) or (f"a {heard.dish_type} dish" if heard.dish_type else "a dish")
    limit = f" under {rupees(state.max_total)}" if state.max_total else ""
    return _offer_options(turn, f"I could not find {dish}{limit} that suits you in {turn.user.city}.")


def _offer_options(turn: "Turn", why: str) -> str:
    """The search tool has already found the closest safe dishes, and the turn remembered them."""
    if turn.state.options:
        return f"{why} You could have:\n{numbered(turn.state.options)}\nWould you like one of these?"
    return f"{why} Would you like {'to give me a higher limit, or ' if turn.state.max_total else ''}to try something else?"


# ---------- edits ----------
def _find_in_cart(turn: "Turn", words: list[str]) -> dict | None:
    items = turn.cart["items"]
    if words:
        return next((item for item in items if set(words) & set(tokenise(item["name"]))), None)
    last = next((item for item in items if item["dish_id"] == turn.state.last_dish_id), None)
    return last or (items[0] if len(items) == 1 else None)


async def _remove(turn: "Turn") -> str:
    names = [item["name"] for item in turn.cart["items"]]
    item = _find_in_cart(turn, turn.heard.food_words)
    if item:
        await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=0)
        return f"Removed {item['name']}."
    if turn.heard.food_words:
        return f"That is not in your cart. You have {' and '.join(names)}."
    return f"Which one should I remove: {' or '.join(names)}?"


async def _reduce(turn: "Turn", by: int) -> str:
    item = _find_in_cart(turn, turn.heard.food_words)
    if not item:
        return f"Which one should I reduce: {' or '.join(i['name'] for i in turn.cart['items'])}?"
    quantity = max(item["quantity"] - by, 0)
    updated = await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=quantity)
    if not updated.ok:
        return updated.message
    return f"Done, {quantity} × {item['name']}." if quantity else f"Removed {item['name']}."


async def _cancel_order(turn: "Turn") -> str:
    latest = await turn.call("track_order")
    if not latest.ok:
        return latest.message
    cancelled = await turn.call("cancel_order", order_id=latest.data["order_id"])
    if cancelled.ok:
        return f"Your order from {latest.data['restaurant']['name']} is cancelled."
    in_cart = ' Your cart is not ordered yet: say "empty my cart" to clear it.' if turn.cart["items"] else ""
    return cancelled.message + in_cart


async def _swap(turn: "Turn") -> str:
    """"swap the paneer for something less spicy": left of "for" is what goes, right is what comes."""
    left, *right = re.split(r"\b(?:for|with|by|to|se)\b", turn.message, maxsplit=1, flags=re.I)
    wish = hear(right[0] if right else turn.message)
    old = _find_in_cart(turn, hear(left).food_words)
    if not old:
        return f"Which one should I swap: {' or '.join(item['name'] for item in turn.cart['items'])}?"

    restaurant = turn.cart["restaurant"]
    wanted = {"restaurant_id": restaurant["restaurant_id"], "max_eta_minutes": 180}
    if wish.food_words:
        wanted["dish"] = " ".join(wish.food_words)
    if wish.dish_type:
        wanted["dish_type"] = wish.dish_type
    if wish.spice == "mild":
        if old["spice_level"] == 0:
            return f"{old['name']} is already the mildest there is (spice level 0). What else would you like instead?"
        wanted["max_spice"] = old["spice_level"] - 1
    if wish.spice == "hot":
        wanted["min_spice"] = min(old["spice_level"] + 1, 5)

    # Without a named dish, look for the same kind of food first.
    attempts = [wanted] if wish.food_words or wish.dish_type else [
        {**wanted, "dish_type": dish_type_of(old["name"])}, wanted]
    for attempt in attempts:
        result = await turn.call("search_restaurants", **attempt)
        matches = result.data["restaurants"][0]["matching_dishes"] if result.data.get("restaurants") else []
        new = next((dish for dish in matches if base_name(dish["name"]) != base_name(old["name"])), None)
        if not new:
            continue
        await turn.call("update_cart_item", dish_id=old["dish_id"], quantity=0)
        added = await turn.call("add_to_cart", dish_id=new["dish_id"], quantity=old["quantity"])
        if not added.ok:  # put the old one back
            await turn.call("add_to_cart", dish_id=old["dish_id"], quantity=old["quantity"])
            return added.message
        return (f"Swapped {old['name']} (spice {old['spice_level']}) for {new['name']} (spice {new['spice_level']}), "
                f"{rupees(new['price'])} each.")
    return f"{restaurant['name']} has nothing suitable to swap {old['name']} for. Should I look at other restaurants?"


async def _add_usual(turn: "Turn") -> str:
    usual = await turn.call("get_usual_order", **({"restaurant": turn.heard.restaurant} if turn.heard.restaurant else {}))
    if not usual.data.get("found"):
        return "I don't know your usual yet, because you have no past orders here. What would you like today?"
    dish = usual.data["dishes"][0]
    added = await turn.call("add_to_cart", dish_id=dish["dish_id"], quantity=dish["typical_quantity"])
    if not added.ok:
        return added.message
    return f"Your usual from {usual.data['restaurant']['name']}: {dish['typical_quantity']} × {dish['name']}."
