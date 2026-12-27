"""Genie: turns one chat message into tool calls and a reply.

A planner (an LLM, or rules when no LLM is available) decides which dishes to look for.
This file decides everything that must not go wrong:
  - the planner is never given place_order; only a user's "yes" reaches it, in Turn.run()
  - rules stated in chat are added to every tool call, whatever the planner passes
  - every cart change ends in a preview
"""
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass

from mcp import Client
from pydantic import BaseModel

from . import db, mcp_server
from .config import HIGH_VALUE_LIMIT
from .errors import AppError
from .format import item_list, numbered, rupees
from .guardrails import DIETS, normalise_allergens, strictest_diet
from .llm import Usage
from .llm_planner import plan_with_llm
from .models import Option, User
from .nlu import accepts_new_cart, clarifying_question, hear, is_explicit_order, is_no, is_yes
from .rule_planner import is_menu_question, plan_with_rules

PLANNER_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "update_cart_item", "view_cart", "preview_order",
                 "track_order", "cancel_order", "get_usual_order"}
TOOLS_WITH_RULES = {"search_restaurants", "get_menu", "add_to_cart", "preview_order"}


# ---------- what Genie remembers between messages (JSON on the conversation) ----------
class Pending(BaseModel):
    """Set after a preview: the only thing a "yes" can confirm."""
    confirmation_id: str
    explicit: bool = False  # True: a bare "yes" is not enough, the user must say "place order"


class ReplaceOffer(BaseModel):
    """A dish that only fits into a new cart. "Yes" then means: start one."""
    dish_id: str
    quantity: int = 1


class ChatState(BaseModel):
    pending: Pending | None = None
    # Rules the user stated in this chat. They only ever get stricter.
    diet: str | None = None
    allergens: list[str] = []
    # Limits for the current order.
    max_total: int | None = None
    max_eta: int | None = None
    # Dishes shown last, so "the second one" can be resolved.
    options: list[Option] = []
    last_dish_id: str | None = None
    # How many the user wanted when we could only offer alternatives.
    wanted_quantity: int | None = None
    replace_offer: ReplaceOffer | None = None
    just_asked: bool = False


@dataclass
class ToolResult:
    ok: bool
    data: dict
    code: str | None = None
    message: str | None = None


async def _load_conversation(user: User, conversation_id: str | None) -> tuple[str, list[dict], ChatState]:
    if conversation_id:
        rows = await db.fetch("SELECT * FROM conversations WHERE id = $1 AND user_id = $2", conversation_id, user.id)
        if not rows:
            raise AppError("CONVERSATION_NOT_FOUND", "No such conversation.", 404)
        return conversation_id, rows[0]["messages"], ChatState(**rows[0]["state"])
    new_id = str(uuid.uuid4())
    await db.fetch("INSERT INTO conversations (id, user_id) VALUES ($1, $2)", new_id, user.id)
    return new_id, [], ChatState()


async def run_turn(user: User, message: str, conversation_id: str | None, emit: Callable[[str, dict], None]):
    """Handles one message. `emit(event, data)` streams what happens to the website."""
    conversation_id, history, state = await _load_conversation(user, conversation_id)
    emit("start", {"conversation_id": conversation_id})
    mcp_server.current_user.set(user)
    # A real MCP client, connected in memory: Genie uses exactly the tools outside assistants get.
    async with Client(mcp_server.server) as client:
        turn = Turn(user, message, state, client, emit)
        await turn.run(history)
    messages = [*history, {"role": "user", "content": message}, {"role": "assistant", "content": turn.reply}][-40:]
    await db.fetch("UPDATE conversations SET messages = $2, state = $3, updated_at = now() WHERE id = $1",
                   conversation_id, messages, state.model_dump())
    emit("done", {
        "conversation_id": conversation_id, "reply": turn.reply, "mode": turn.mode, "tool_calls": turn.tool_calls,
        "usage": asdict(turn.usage), "awaiting_confirmation": state.pending is not None,
    })


class Turn:
    """Everything that happens between one user message and Genie's reply."""

    def __init__(self, user: User, message: str, state: ChatState, client: Client, emit: Callable[[str, dict], None]):
        self.user, self.message, self.state, self.client, self.emit = user, message, state, client, emit
        self.heard = hear(message)
        self.cart: dict = {"items": [], "restaurant": None, "total": 0}
        self.reply = ""
        self.mode = "code"  # which part produced the answer: code, rules, or a model name
        self.usage = Usage()
        self.tool_calls = 0
        self.cart_needs_preview = False
        self.alternatives: list[Option] = []  # what to offer when a search found nothing
        self.last_preview: dict | None = None

    # ---------- talking ----------
    def stream(self, text: str):
        self.reply += text
        self.emit("delta", {"text": text})

    def say(self, text: str):
        """Adds a new paragraph to the reply."""
        self.stream(f"\n\n{text}" if self.reply and not self.reply.endswith("\n") else text)

    # ---------- tools ----------
    async def call(self, name: str, /, **args) -> ToolResult:
        """What the planners get: every tool, minus the power to order."""
        if name not in PLANNER_TOOLS:
            return ToolResult(False, {}, "NOT_ALLOWED", "Only the user can place an order, by replying yes to the preview.")
        return await self._invoke(name, args)

    async def _invoke(self, name: str, args: dict) -> ToolResult:
        """The only way to reach a tool. Adds the user's rules, and reports the call to the website."""
        args = self._with_rules(name, args)
        self.tool_calls += 1
        call_id = f"t{self.tool_calls}"
        self.emit("tool_call", {"id": call_id, "name": name, "args": args})
        started = time.perf_counter()
        result = _to_result(await self.client.call_tool(name, args))
        self.emit("tool_result", {
            "id": call_id, "name": name, "ok": result.ok, "ms": round((time.perf_counter() - started) * 1000),
            "summary": _summarise(name, result),
            "result": result.data if result.ok else {"code": result.code, "message": result.message},
        })
        self._remember(name, args, result)
        return result

    def _with_rules(self, name: str, args: dict) -> dict:
        args = dict(args)
        if name in TOOLS_WITH_RULES and args.get("diet") in (None, *DIETS):  # the tool rejects any other value
            diet = strictest_diet(self.state.diet, self.heard.diet, args.get("diet"))
            asked = args.get("avoid_allergens") or []
            allergens = normalise_allergens([*self.state.allergens, *([asked] if isinstance(asked, str) else asked)])
            if diet != "nonveg":
                args["diet"] = diet
            if allergens:
                args["avoid_allergens"] = allergens
        if name == "search_restaurants":
            if self.state.max_total:
                args["max_price"] = min(int(args.get("max_price") or self.state.max_total), self.state.max_total)
            if self.state.max_eta:
                args.setdefault("max_eta_minutes", self.state.max_eta)
        if name == "add_to_cart" and self.state.max_total:
            args["max_total"] = self.state.max_total
        return args

    def _remember(self, name: str, args: dict, result: ToolResult):
        """Keeps the chat state in step with what the tools did."""
        state = self.state
        if name == "search_restaurants" and result.ok:
            alternatives = [Option(**alternative) for alternative in result.data["alternatives"]]
            self.alternatives = self.alternatives or alternatives  # the first search is closest to what was asked
            state.options = alternatives or [
                Option(**hit["matching_dishes"][0], restaurant=hit["name"], restaurant_id=hit["restaurant_id"])
                for hit in result.data["restaurants"][:5]]
        elif name in ("add_to_cart", "update_cart_item"):
            if result.ok:
                self.cart_needs_preview = True
                state.pending = state.replace_offer = None
                if args.get("quantity") != 0:
                    state.last_dish_id = args["dish_id"]
                self.emit("cart", result.data)
            elif result.code == "DIFFERENT_RESTAURANT" or (result.code == "OVER_STATED_BUDGET" and self.cart["items"]):
                state.replace_offer = ReplaceOffer(dish_id=args["dish_id"], quantity=args.get("quantity", 1))
        elif name == "preview_order" and result.ok:
            self.cart_needs_preview = False
            self.last_preview = result.data
            state.pending = Pending(confirmation_id=result.data["confirmation_id"])
            self.emit("preview", result.data)

    # ---------- the turn ----------
    async def run(self, history: list[dict]):
        state, message = self.state, self.message
        new_rules = self._remember_stated_rules()
        pending, just_asked = state.pending, state.just_asked
        state.just_asked = False

        # "Yes" and "no" to a preview are handled by code alone.
        if pending and is_yes(message):
            if pending.explicit and not is_explicit_order(message):
                self.say("To be sure I got that right: reply **place order** and I will order what is in your cart.")
            else:
                await self._confirm_order(pending.confirmation_id)
        elif pending and is_no(message) and not self.heard.food_words:  # "cancel the idli" is an edit
            state.pending = None
            self.say("Okay, I have not ordered anything. Your cart is still there. What would you like to change?")
        elif state.replace_offer and accepts_new_cart(message):
            added = await self._invoke("add_to_cart", {**state.replace_offer.model_dump(), "replace_cart": True})
            if added.ok:
                await self._show_preview()
            else:
                self.say(added.message)
        else:
            # Anything else ends the pending confirmation: a later "yes" needs a new preview.
            state.pending = state.replace_offer = None
            await self._load_cart(new_rules)
            question = clarifying_question(message, self.heard, cart_empty=not self.cart["items"],
                                           has_options=bool(state.options), just_asked=just_asked)
            if question:
                state.just_asked = True
                self.say(question)
            else:
                await self._plan(history)

    def _remember_stated_rules(self) -> bool:
        """Stores rules and limits from this message. True when a rule about food is new."""
        state, heard = self.state, self.heard
        new_rules = not set(heard.allergens) <= set(state.allergens) or (heard.diet_is_personal and bool(heard.diet))
        state.allergens = list(dict.fromkeys([*state.allergens, *heard.allergens]))
        if heard.diet_is_personal and heard.diet:
            state.diet = strictest_diet(state.diet, heard.diet)
        if heard.max_total:
            state.max_total = heard.max_total
        elif heard.no_limit:
            state.max_total = None
        if heard.max_eta:
            state.max_eta = heard.max_eta
        return new_rules

    async def _load_cart(self, new_rules: bool):
        self.cart = (await self._invoke("view_cart", {})).data
        # The user saw a total above their limit and carried on ("make it two"), so it no longer holds.
        if self.state.max_total and not self.heard.max_total and self.cart["total"] > self.state.max_total:
            self.state.max_total = None
        if not (new_rules and self.cart["items"]):
            return
        # A rule stated now also applies to what is already in the cart.
        menu = await self._invoke("get_menu", {"restaurant_id": self.cart["restaurant"]["restaurant_id"]})
        dishes = {dish["dish_id"]: dish for dish in menu.data["dishes"]}
        for item in self.cart["items"]:
            dish = dishes[item["dish_id"]]
            if not dish["allowed"]:
                self.cart = (await self._invoke("update_cart_item", {"dish_id": item["dish_id"], "quantity": 0})).data
                self.say(f"I removed {item['name']} from your cart, because it {' and '.join(dish['blocked_reasons'])}.")

    async def _plan(self, history: list[dict]):
        """Lets a planner act, then makes sure that a changed cart is shown before anything can be ordered."""
        # Remembered here, not in a planner, because the planner can change between two messages.
        if self.heard.food_words or self.heard.dish_type:
            self.state.wanted_quantity = self.heard.quantity
        by_llm = not is_menu_question(self) and await plan_with_llm(self, history)
        if not by_llm:
            self.mode = "rules"
            self.say(await plan_with_rules(self))
        asks_something = self.reply.rstrip().endswith("?")

        if self.cart_needs_preview:
            if (await self._invoke("view_cart", {})).data["items"]:
                await self._show_preview()
            else:
                self.say("Your cart is empty now.")
        elif self.state.pending:
            self.say(self._preview_text(self.last_preview))
        elif by_llm and self.alternatives and not self.state.replace_offer:
            # Written by code, from tool results, so Genie can only offer dishes that exist and are safe.
            self.state.options = self.alternatives
            self.say(f"You could have:\n{numbered(self.state.options)}\nWould you like one of these?")

        # If the model also asked something, a bare "yes" would be ambiguous.
        if self.state.pending and by_llm and asks_something:
            self.state.pending.explicit = True
            self.say("Reply **place order** to confirm the order itself.")

    # ---------- preview and order ----------
    async def _show_preview(self):
        preview = await self._invoke("preview_order", {})
        self.say(self._preview_text(preview.data) if preview.ok else preview.message)

    def _preview_text(self, preview: dict) -> str:
        notes = list(preview["warnings"])
        if self.state.max_eta and preview["eta_minutes"] > self.state.max_eta:
            notes.append(f"This is slower than the {self.state.max_eta} minutes you asked for.")
        if self.state.max_total and preview["total"] > self.state.max_total:
            notes.append(f"This is above the {rupees(self.state.max_total)} you asked for.")
        if preview["total"] > HIGH_VALUE_LIMIT:
            notes.append(f"It is above {rupees(HIGH_VALUE_LIMIT)}, so I will ask you twice.")
        lines = [
            f"**Cart preview:** {item_list(preview['items'])} from {preview['restaurant']['name']}. "
            f"Total {rupees(preview['total'])}, arriving in about {preview['eta_minutes']} minutes at {preview['address']}.",
            " ".join(notes), "Reply **yes** to place this order, or tell me what to change."]
        return "\n".join(line for line in lines if line)

    async def _confirm_order(self, confirmation_id: str):
        """The only code path that calls place_order."""
        self.state.pending = None
        placed = await self._invoke("place_order", {"confirmation_id": confirmation_id})
        order = placed.data
        if placed.ok:
            self.state.max_total = self.state.max_eta = self.state.last_dish_id = None
            self.state.options = []
            self.emit("order", order)
            self.emit("cart", (await self._invoke("view_cart", {})).data)
            self.say(f"Order placed! {item_list(order['items'])} from {order['restaurant']['name']}, "
                     f"{rupees(order['total'])}. It should arrive in about {order['eta_minutes']} minutes. "
                     "I'll post updates here.")
        elif placed.code == "SECOND_CONFIRMATION_REQUIRED":
            self.state.pending = Pending(confirmation_id=order["confirmation_id"])
            self.emit("second_confirmation", order)
            self.say(f"Just checking once more, because {' and '.join(order['reasons'])}. Nothing is ordered yet. "
                     f"Should I really place this order for {rupees(order['total'])}?")
        elif placed.code == "CART_CHANGED":
            self.say("Your cart changed since I showed it to you, so I have not ordered yet. This is the new version:")
            await self._show_preview()
        elif placed.code in ("CONFIRMATION_EXPIRED", "CONFIRMATION_USED"):
            self.say("That preview is no longer valid, so I have not ordered yet. Here is a fresh one:")
            await self._show_preview()
        else:
            self.say(placed.message)


def _to_result(raw) -> ToolResult:
    if not raw.is_error:
        return ToolResult(True, raw.structured_content)
    text = raw.content[0].text if raw.content else "The tool failed."
    try:
        details = json.loads(text)["error"]
        return ToolResult(False, details, details.pop("code"), details.pop("message"))
    except (ValueError, KeyError, TypeError):
        return ToolResult(False, {}, "INVALID_INPUT", text)  # the arguments did not fit the input schema


def _summarise(name: str, result: ToolResult) -> str:
    """One readable line per tool call, for the trace in the chat."""
    data = result.data
    if not result.ok:
        return result.message
    if name == "search_restaurants":
        if data["restaurants"]:
            best = data["restaurants"][0]
            return f"{data['total_matches']} restaurants match. Best: {best['matching_dishes'][0]['name']} at {best['name']}"
        return "No match" + (f", {data['blocked_matches'][0]['name']} is blocked for you" if data["blocked_matches"] else "")
    if name == "get_menu":
        safe = sum(dish["allowed"] for dish in data["dishes"])
        return f"{len(data['dishes'])} dishes at {data['restaurant']['name']}, {safe} safe for you"
    if name == "preview_order":
        return f"Total {rupees(data['total'])}, confirmation id issued"
    if name == "get_usual_order":
        return f"{data['dishes'][0]['name']} from {data['restaurant']['name']}" if data["found"] else "No past orders yet"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"Order {data['order_id']} is {data['status']}"
    return f"{item_list(data['items'])}, {rupees(data['total'])}" if data["items"] else "Cart is empty"
