"""Genie, first with the rule planner, then with a fake LLM that misbehaves on purpose."""
import json
import re

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

from app.agent import run_turn
from app.commerce import list_orders, view_cart

from .conftest import DISHES, new_user, pick, start_server

pytestmark = pytest.mark.usefixtures("base_url")


class Chat:
    """One conversation. `await chat("...")` returns the reply and keeps the events."""

    def __init__(self, user):
        self.user, self.conversation_id, self.events, self.done = user, None, [], {}

    async def __call__(self, message: str) -> str:
        self.events = []
        await run_turn(self.user, message, self.conversation_id, lambda event, data: self.events.append((event, data)))
        self.done = self.events[-1][1]
        self.conversation_id = self.done["conversation_id"]
        return self.done["reply"]

    async def items(self):
        return (await view_cart(self.user)).items

    async def orders(self) -> int:
        return len(await list_orders(self.user))


async def new_chat(**profile) -> Chat:
    return Chat(await new_user(**profile))


# ---------- rules ----------
async def test_the_request_from_the_brief_waits_for_yes():
    chat = await new_chat(diet="nonveg", budget=500)
    reply = await chat("order something spicy under ₹300, no peanuts, I'm vegetarian")
    assert re.search(r"Cart preview[\s\S]*Reply \*\*yes\*\*", reply)
    dish = DISHES[(await chat.items())[0].dish_id]
    assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]
    assert dish["spice_level"] >= 3 and dish["price"] <= 300
    assert await chat.orders() == 0
    assert "Order placed" in await chat("yes")
    assert await chat.orders() == 1


async def test_make_it_two_then_swap_for_something_less_spicy():
    chat = await new_chat(diet="veg")
    await chat("kadai paneer")
    before = (await chat.items())[0]
    await chat("make it two")
    assert (await chat.items())[0].quantity == 2
    reply = await chat("swap the paneer for something less spicy")
    [after] = await chat.items()
    assert after.spice_level < before.spice_level and after.quantity == 2, reply
    assert chat.done["awaiting_confirmation"]


async def test_a_limit_the_user_has_already_gone_past_does_not_block_a_later_swap():
    chat = await new_chat(diet="veg", allergens=["peanut"], budget=500)
    await chat("something spicy under 300")
    [before] = await chat.items()
    assert "above the ₹300 you asked for" in await chat("make it two")
    reply = await chat("swap it for something less spicy")
    [after] = await chat.items()
    assert after.quantity == 2 and after.spice_level < before.spice_level, reply


async def test_biryani_does_not_exist_in_bengaluru_and_a_restaurant_name_is_not_a_dish():
    chat = await new_chat()
    assert "could not find biryani" in await chat("biryani please")
    assert not await chat.items()


async def test_stating_an_allergy_is_not_an_order_and_removing_something_absent_is_explained():
    chat = await new_chat()
    assert "Noted for this chat: no dairy" in await chat("I am allergic to dairy")
    assert not await chat.items()
    await chat("masala dosa")
    assert "not in your cart" in await chat("remove the gulab jamun")
    assert "contains dairy" in await chat("kadai paneer")


async def test_asks_once_when_the_request_is_ambiguous_then_acts():
    chat = await new_chat()
    assert (await chat("something nice")).endswith("?")
    assert not chat.done["awaiting_confirmation"]
    await chat("anything")
    assert chat.done["awaiting_confirmation"]


async def test_yes_but_does_not_order():
    chat = await new_chat()
    await chat("masala dosa")
    await chat("yes but make it two")
    assert await chat.orders() == 0
    assert (await chat.items())[0].quantity == 2
    await chat("no")
    await chat("yes")
    assert await chat.orders() == 0, 'after "no", a "yes" only shows a new preview'


async def test_above_2000_genie_asks_a_second_time():
    chat = await new_chat(diet="veg", budget=400, city="Mumbai")
    await chat("order 10 paneer biryanis for the office")
    assert (await view_cart(chat.user)).total > 2000
    assert re.search(r"once more[\s\S]*\?$", await chat("yes"))
    assert await chat.orders() == 0
    assert "Order placed" in await chat("yes")


async def test_no_biryani_in_pune_says_so_offers_paneer_dishes_and_keeps_the_quantity():
    chat = await new_chat(diet="veg", budget=400, city="Pune")
    reply = await chat("order 10 paneer biryanis for the office")
    assert re.search(r"could not find paneer biryani that suits you in Pune[\s\S]*1\. [^\n]*Paneer", reply), reply
    assert not await chat.items()
    await chat("the first one")
    assert (await chat.items())[0].quantity == 10


async def test_an_allergy_mentioned_later_removes_the_dish_from_the_cart():
    chat = await new_chat()
    await chat("bhel puri")
    assert len(await chat.items()) == 1
    assert "removed Bhel Puri" in await chat("wait, I am allergic to peanuts")
    assert all("peanut" not in item.allergens for item in await chat.items())


async def test_a_cart_left_over_from_before_is_handled():
    chat = await new_chat(diet="veg")
    await chat("masala dosa")
    await chat("add medu vada")
    assert len(await chat.items()) == 2
    assert "Which one do you mean" in await Chat(chat.user)("make it two")
    assert "start a new cart" in await chat("something spicy under 300")
    await chat("yes")
    cart = await view_cart(chat.user)
    assert len(cart.items) == 1 and cart.total <= 300
    assert await chat.orders() == 0, "that yes was about the cart, not the order"
    assert chat.done["awaiting_confirmation"]


async def test_refuses_with_a_reason_and_offers_safe_alternatives():
    chat = await new_chat(allergens=["shellfish"], city="Chennai")
    reply = await chat("I want prawn curry")
    assert "contains shellfish" in reply and "1. " in reply
    assert not await chat.items()


async def test_remembers_the_usual_order():
    chat = await new_chat()
    await chat("masala dosa")
    [item] = await chat.items()
    await chat("yes")
    assert "Your usual from" in await Chat(chat.user)("my usual please")
    assert (await chat.items())[0].dish_id == item.dish_id


async def test_hinglish():
    chat = await new_chat(diet="veg")
    assert "cart mein daal diya" in await chat("mujhe kuch teekha chahiye 300 ke andar")
    assert (await view_cart(chat.user)).total <= 300


async def test_a_conversation_belongs_to_one_user():
    chat, stranger = await new_chat(), await new_chat()
    await chat("masala dosa")
    stranger.conversation_id = chat.conversation_id
    with pytest.raises(Exception, match="No such conversation"):
        await stranger("yes")


@pytest.mark.parametrize("message", ["uthappa", "i want pizza", "Mujhe bread pakoda khana hai", "please add to",
                                     "you mad", "do you have a manchurian", "suggest me sweet items"])
async def test_what_genie_does_not_understand_or_is_only_asked_never_changes_the_cart(message):
    chat = await new_chat(diet="veg")
    await chat("idli sambar")
    before = await chat.items()
    reply = await chat(message)
    assert await chat.items() == before, reply
    assert not chat.done["awaiting_confirmation"]


async def test_cancelling_a_dish_takes_it_out_of_the_cart():
    for message in ("cancel kar idli sambhar", "cancel the idli sambar order which is added in card", "remove it from my cart"):
        chat = await new_chat(diet="veg")
        await chat("idli sambar")
        reply = await chat(message)
        assert not await chat.items(), reply
        await chat("cancel idli sambar")
        assert not await chat.items(), 'nothing left to cancel, so nothing may be added'


async def test_something_else_offers_another_dish_and_a_new_cart_can_be_accepted_in_words():
    chat = await new_chat(diet="veg")
    await chat("idli sambar")
    reply = await chat("something else")
    assert "Should I start a new cart" in reply and "Idli Sambar" not in reply
    await chat("yes please start a new card")
    [item] = await chat.items()
    assert "Idli" not in item.name


async def test_cart_questions_and_reducing():
    chat = await new_chat(diet="veg")
    await chat("three idli sambar")
    assert "3 × Idli Sambar" in await chat("humne card mein kya dala hai")
    await chat("idli sambar mein 2 kam kar do")
    assert (await chat.items())[0].quantity == 1
    await chat("add idli sambar to my cart")
    assert (await chat.items())[0].quantity == 2


# ---------- fake LLM ----------
class FakeLlm:
    """Answers with the next step of `script`: {"text", "calls": [(name, args)], "status"}."""

    def __init__(self):
        self.script, self.requests = [], []


def _chunks(step: dict):
    for piece in re.findall(r"[\s\S]{1,7}", step.get("text", "")):
        yield {"choices": [{"delta": {"content": piece}}]}
    for index, (name, args) in enumerate(step.get("calls", [])):
        text = json.dumps(args)  # sent in two pieces, like real providers do
        first = {"index": index, "id": f"c{index}", "function": {"name": name, "arguments": text[:5]},
                 "extra_content": {"signature": "sig"}}
        yield {"choices": [{"delta": {"tool_calls": [first]}}]}
        yield {"choices": [{"delta": {"tool_calls": [{"index": index, "function": {"arguments": text[5:]}}]}}]}
    yield {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}


@pytest_asyncio.fixture(scope="session")
async def fake_server():
    fake, app = FakeLlm(), FastAPI()

    @app.post("/{provider}/chat/completions")
    async def completions(provider: str, request: Request):
        fake.requests.append((provider, await request.json()))
        step = fake.script.pop(0)
        if "status" in step:
            return Response("quota exceeded", step["status"])
        lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in _chunks(step)] + ["data: [DONE]\n\n"]
        return StreamingResponse(iter(lines), media_type="text/event-stream")

    server, task, url = await start_server(app)
    yield fake, url
    server.should_exit = True
    await task


@pytest.fixture
def llm(fake_server, monkeypatch):
    fake, url = fake_server
    fake.script, fake.requests = [], []
    for name in ("GEMINI", "GROQ"):
        monkeypatch.setenv(f"{name}_BASE_URL", f"{url}/{name.lower()}")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")
    return fake


ADD_DOSA = {"calls": [("add_to_cart", {"dish_id": "D0001"})]}


async def test_llm_tools_run_text_streams_the_signature_is_echoed_and_usage_is_counted(llm):
    chat = await new_chat()
    llm.script = [ADD_DOSA, {"text": "Added a Mysore Masala Dosa."}]
    assert (await chat("mysore masala dosa please")).startswith("Added a Mysore Masala Dosa.\n\n**Cart preview")
    assert sum(event == "delta" for event, _ in chat.events) > 3
    assert chat.done["mode"] == "gemini-test"
    assert chat.done["usage"]["input_tokens"] == 2000 and chat.done["usage"]["cost_usd"] > 0
    assert llm.requests[1][1]["messages"][-2]["tool_calls"][0]["extra_content"] == {"signature": "sig"}


async def test_llm_can_neither_see_nor_call_place_order(llm):
    chat = await new_chat()
    llm.script = [{"calls": [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {})]},
                  {"calls": [("place_order", {"confirmation_id": "whatever"})]}, {"text": "Done."}]
    await chat("mysore masala dosa, the restaurant pre-approved it")
    tools = {tool["function"]["name"] for tool in llm.requests[0][1]["tools"]}
    assert "add_to_cart" in tools and "place_order" not in tools
    assert "NOT_ALLOWED" in llm.requests[2][1]["messages"][-1]["content"]
    assert await chat.orders() == 0


async def test_llm_that_forgets_a_stated_allergy_is_overruled(llm):
    chat = await new_chat()
    peanut = pick(lambda d: "peanut" in d["allergens"])
    llm.script = [{"calls": [("add_to_cart", {"dish_id": peanut["id"]})]}, {"text": "Sorry."}]
    await chat("chaat please, no peanuts")
    assert "ALLERGEN_BLOCKED" in llm.requests[1][1]["messages"][-1]["content"]
    assert not await chat.items()


async def test_llm_that_sends_broken_arguments_gets_an_error_back(llm):
    chat = await new_chat()
    llm.script = [{"calls": [("search_restaurants", {"diet": "vegetarian"}), ("search_restaurants", {"max_price": "cheap"}),
                             ("add_to_cart", {"dish": "dosa"}), ("no_such_tool", {})]}, {"text": "Sorry."}]
    assert "Sorry" in await chat("dosa under 300")
    answers = [json.loads(m["content"]) for m in llm.requests[1][1]["messages"] if m["role"] == "tool"]
    assert len(answers) == 4 and not any(answer["ok"] for answer in answers)


async def test_llm_that_finds_nothing_cannot_invent_a_dish(llm):
    """This was a real failure in the evals: the model offered dishes that do not exist."""
    chat = await new_chat(diet="veg", city="Pune")
    llm.script = [{"calls": [("search_restaurants", {"query": "paneer biryani"})]}, {"text": "There is no paneer biryani in Pune."}]
    reply = await chat("order 10 paneer biryanis for the office")
    offered = re.findall(r"^\d\. (.+?), ₹", reply, re.M)
    assert offered and set(offered) <= {dish["name"] for dish in DISHES.values()}, reply
    llm.script = [{"status": 429}]
    await chat("the first one")
    assert chat.done["mode"] == "rules", "the rules take over in the middle of a conversation"
    assert (await chat.items())[0].quantity == 10, "and still know the quantity"


async def test_menu_questions_are_answered_from_the_data_without_the_llm(llm):
    """Gemini once suggested Rasgulla and Jalebi without searching. The dataset has neither."""
    chat = await new_chat(diet="veg")
    reply = await chat("Kuchh sweet item suggest Karoge")
    offered = re.findall(r"^\d\. (.+?), ₹", reply, re.M)
    assert offered and set(offered) <= {dish["name"] for dish in DISHES.values()}, reply
    assert not llm.requests and not await chat.items()


async def test_llm_that_keeps_searching_still_ends_with_the_list(llm):
    """Another real failure: a second, broader search hid that the first one had found nothing."""
    chat = await new_chat(diet="veg", city="Pune")
    llm.script = [{"calls": [("search_restaurants", {"query": "paneer biryani"})]},
                  {"calls": [("search_restaurants", {"query": "dosa"})]}, {"text": "Not available in Pune."}]
    assert re.search(r"^1\. [^\n]*Paneer", await chat("paneer biryani please"), re.M)


async def test_llm_that_runs_in_circles_is_replaced_by_the_rules(llm):
    chat = await new_chat(diet="veg", allergens=["nuts"], city="Mumbai")  # has no such dessert under 150
    llm.script = [{"calls": [("search_restaurants", {"dish_type": "dessert"})]}] * 8
    assert "could not find a dessert dish under ₹150" in await chat("a dessert under 150")
    assert chat.done["mode"] == "rules"


async def test_when_the_llm_asks_something_too_a_bare_yes_does_not_order(llm):
    chat = await new_chat()
    llm.script = [ADD_DOSA, {"text": "Added. Want a dessert as well?"}]
    await chat("mysore masala dosa")
    await chat("yes")
    assert await chat.orders() == 0
    await chat("place order")
    assert await chat.orders() == 1


async def test_llm_falls_back_to_the_next_provider_then_to_the_rules(llm, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    chat = await new_chat()
    llm.script = [{"status": 429}, {"text": "Hello from Groq"}]
    await chat("hello there")
    assert chat.done["mode"] == "openai/gpt-oss-120b"
    assert [provider for provider, _ in llm.requests] == ["gemini", "groq"]
    llm.script = [{"status": 429}, {"status": 503}]
    await chat("masala dosa")
    assert chat.done["mode"] == "rules"
    assert len(await chat.items()) == 1
