"""The public surface over real HTTP, including the official MCP client."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app import db
from app.demo import DEMO_LOGIN
from app.geo import AREAS

from .conftest import pick

REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
                  "track_order", "cancel_order"}


async def eval_token(http, **profile) -> dict:
    """Creates a user and returns the headers that sign in as them."""
    response = await http.post("/api/eval/token", json={"budget": 5000, "city": "Bengaluru", **profile})
    return {"Authorization": f"Bearer {response.json()['token']}"}


@asynccontextmanager
async def mcp_client(base_url: str, headers: dict):
    async with httpx.AsyncClient(headers=headers, timeout=30) as http_client:
        async with Client(streamable_http_client(f"{base_url}/mcp", http_client=http_client)) as client:
            async def call(name: str, **args):
                result = await client.call_tool(name, args)
                return result.content[0].text if result.is_error else result.structured_content
            yield client, call


async def test_health_checks_answer_get_and_head(http):
    for path in ("/healthz", "/healthz/db"):
        assert (await http.get(path)).json() == {"ok": True}
        assert (await http.head(path)).status_code == 200


async def test_eval_token_contract(http):
    response = await http.post("/api/eval/token", json={
        "diet": "jain", "allergens": ["Peanuts"], "city": "Mumbai", "budget": 500})
    assert response.status_code == 200
    user = (await http.get("/api/me", headers={"Authorization": f"Bearer {response.json()['token']}"})).json()["user"]
    assert (user["diet"], user["allergens"], user["city"], user["budget"]) == ("jain", ["peanut"], "Mumbai", 500)
    assert (await http.post("/api/eval/token", json={"diet": "carnivore"})).status_code == 400
    assert (await http.post("/api/eval/token")).status_code == 200


async def test_mcp_needs_a_bearer_token_and_ignores_cookies(http):
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    denied = await http.post("/mcp", json=rpc)
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"].startswith("Bearer")
    assert (await http.post("/mcp", json=rpc, headers={"Authorization": "Bearer wrong"})).status_code == 401
    headers = await eval_token(http)
    cookie = {"Cookie": f"twiggy_session={headers['Authorization'].split()[1]}"}
    assert (await http.get("/api/me", headers=cookie)).status_code == 200
    assert (await http.post("/mcp", json=rpc, headers=cookie)).status_code == 401
    assert (await http.get("/mcp", headers=headers)).status_code == 405
    assert (await http.options("/mcp")).headers["access-control-allow-origin"] == "*"


async def test_mcp_tools_are_typed_and_the_whole_ordering_flow_works(http, base_url):
    async with mcp_client(base_url, await eval_token(http, diet="veg", allergens=["peanut"])) as (client, call):
        tools = (await client.list_tools()).tools
        assert REQUIRED_TOOLS <= {tool.name for tool in tools}
        assert all(tool.input_schema["type"] == "object" and tool.output_schema["properties"] for tool in tools)
        assert "address" not in json.dumps([tool.input_schema for tool in tools]), "no tool can change the address"

        assert (await call("search_restaurants", query="dosa"))["total_matches"] > 0
        assert len((await call("get_menu", restaurant_id="R001"))["dishes"]) == 25
        trap = pick(lambda d: "peanut" in d["allergens"] and d["veg_type"] == "veg")
        assert "ALLERGEN_BLOCKED" in await call("add_to_cart", dish_id=trap["id"])
        assert isinstance(await call("add_to_cart", dish_id="D0001", quantity=-1), str), "refused by the input schema"
        assert (await call("add_to_cart", dish_id="D0001"))["total"] == 343

        assert isinstance(await call("place_order"), str), "confirmation_id is required"
        assert "INVALID_CONFIRMATION" in await call("place_order", confirmation_id="guess")
        preview = await call("preview_order")
        order = await call("place_order", confirmation_id=preview["confirmation_id"])
        assert order["status"] == "PLACED"
        assert (await call("track_order", order_id=order["order_id"]))["order_id"] == order["order_id"]
        assert (await call("cancel_order", order_id=order["order_id"]))["status"] == "CANCELLED"
        assert (await call("view_cart"))["items"] == []


async def test_mcp_keeps_users_apart_when_many_call_at_the_same_time(http, base_url):
    """All users share one server object, so this is the test that must never fail."""
    async def shop_as(quantity: int):
        headers = await eval_token(http, budget=quantity * 1000)
        async with mcp_client(base_url, headers) as (_, call):
            await call("add_to_cart", dish_id="D0001", quantity=quantity)
            for _ in range(5):
                cart = await call("view_cart")
                assert (cart["budget"], cart["total"]) == (quantity * 1000, quantity * 343)
    await asyncio.gather(*(shop_as(quantity) for quantity in range(1, 21)))


async def test_mcp_accepts_a_plain_json_client(http):
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_cart", "arguments": {}}}
    for accept in ("application/json", "*/*", "application/json, text/event-stream"):
        response = await http.post("/mcp", json=rpc, headers={**await eval_token(http), "Accept": accept})
        assert response.status_code == 200, (accept, response.text)
        assert response.json()["result"]["structuredContent"]["total"] == 0


async def test_website_signup_profile_and_order(http):
    profile = {"name": "Asha", "city": "Bengaluru", "area": "Koramangala", "address": "5th Block", "diet": "veg",
               "allergens": ["peanut"], "budget": 600}
    signup = await http.post("/api/auth/signup", json={**profile, "email": "asha@example.test", "password": "secret-enough"})
    assert signup.status_code == 201
    assert "HttpOnly" in signup.headers["set-cookie"]
    assert "password" not in signup.text  # the client keeps the cookie for the calls below

    token = (await http.post("/api/mcp-token")).json()["token"]
    relaxed = {**profile, "allergens": [], "address": "5th Block, Koramangala, Bengaluru"}
    as_assistant = {"Authorization": f"Bearer {token}"}
    assert (await http.put("/api/profile", json=relaxed, headers=as_assistant)).status_code == 403
    updated = (await http.put("/api/profile", json=relaxed)).json()["user"]
    assert updated["address"] == "5th Block, Koramangala, Bengaluru", "the area is not added twice"

    await http.post("/api/cart/items", json={"dish_id": "D0001"})
    preview = (await http.post("/api/orders/preview")).json()
    assert (await http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})).status_code == 201
    assert len((await http.get("/api/orders")).json()["orders"]) == 1
    found = (await http.get("/api/restaurants", params={"query": "dosa", "veg": "true", "max_price": 300})).json()
    assert found["restaurants"][0]["matching_dishes"][0]["price"] <= 300
    await http.post("/api/auth/logout")
    assert (await http.get("/api/me")).status_code == 401


async def test_meta_has_what_the_signup_form_needs(http):
    meta = (await http.get("/api/meta")).json()
    assert {"name": "Indiranagar"} in meta["areas"]["Bengaluru"]
    assert meta["diets"] == ["jain", "veg", "eggetarian", "nonveg"]
    assert "peanut" in meta["allergens"] and meta["llm"] is None


async def test_errors_have_one_shape(http):
    headers = await eval_token(http)
    for response, status, code in [
        (await http.get("/api/nope"), 404, "NOT_FOUND"),
        (await http.get("/api/restaurants/R999/menu", headers=headers), 404, "RESTAURANT_NOT_FOUND"),
        (await http.post("/api/cart/items", content="{", headers=headers), 400, "INVALID_INPUT"),
        (await http.post("/api/chat", json={"message": "x" * 200_000}, headers=headers), 413, "TOO_LARGE"),
    ]:
        assert (response.status_code, response.json()["error"]["code"]) == (status, code)


async def test_mcp_tokens_last_one_day_and_can_be_cancelled_early(http):
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    form = {"email": "tokens@example.test", "password": "long-enough-1", "name": "Tara", "city": "Pune", "area": next(iter(AREAS["Pune"])),
            "address": "1 Lane", "diet": "veg", "allergens": [], "budget": 500}
    assert (await http.post("/api/auth/signup", json=form)).status_code == 201

    async def new_token() -> dict:
        return {"Authorization": f"Bearer {(await http.post('/api/mcp-token')).json()['token']}"}

    async def works(headers: dict) -> bool:
        return (await http.post("/mcp", json=rpc, headers=headers)).status_code == 200

    first, second = await new_token(), await new_token()
    assert await works(first) and await works(second)
    [row] = await db.fetch("SELECT max(expires_at) - now() AS left FROM auth_tokens t JOIN users u ON u.id = t.user_id "
                           "WHERE u.email = $1 AND kind = 'mcp'", form["email"])
    assert timedelta(hours=23) < row["left"] <= timedelta(days=1)

    async with httpx.AsyncClient(base_url=http.base_url) as assistant:  # without the website's cookie
        assert (await assistant.delete("/api/mcp-token", headers=first)).status_code == 403
    assert (await http.get("/api/mcp-token")).json() == {"active": 2}
    assert (await http.delete("/api/mcp-token")).json() == {"active": 0}
    assert not await works(first) and not await works(second)
    assert (await http.get("/api/me")).status_code == 200, "the website login stays"


async def test_the_demo_login_starts_clean_every_time(http):
    for _ in range(2):
        assert (await http.post("/api/auth/login", json=DEMO_LOGIN)).status_code == 200
        assert (await http.get("/api/cart")).json()["items"] == []
        assert (await http.get("/api/orders")).json()["orders"] == []
        await http.post("/api/cart/items", json={"dish_id": "D0001"})
        preview = (await http.post("/api/orders/preview")).json()
        order = await http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        assert order.json()["status"] == "PLACED"
        assert len((await http.post("/api/cart/items", json={"dish_id": "D0001"})).json()["items"]) == 1
    assert (await http.get("/api/me")).json()["user"]["address"] == "12, 100 Feet Road, Indiranagar, Bengaluru"


async def test_group_order_friends_add_host_rules_apply_and_an_old_confirmation_dies(http):
    headers = await eval_token(http, allergens=["peanut"])
    assert (await http.post("/api/group", headers=headers)).status_code == 409, "needs a cart first"
    await http.post("/api/cart/items", json={"dish_id": "D0001"}, headers=headers)
    code = (await http.post("/api/group", headers=headers)).json()["code"]
    preview = (await http.post("/api/orders/preview", headers=headers)).json()

    page = (await http.get(f"/api/group/{code}")).json()
    assert all("peanut" not in dish["allergens"] for dish in page["dishes"])
    assert not {"address", "budget"} & set(page)
    added = await http.post(f"/api/group/{code}/items", json={"name": "Ravi", "dish_id": "D0001", "quantity": 1})
    assert "Ravi" in [item["added_by"] for item in added.json()["items"]]
    late = await http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers)
    assert late.json()["error"]["code"] == "CART_CHANGED"
    assert (await http.get("/api/group/nope")).status_code == 404


async def test_live_updates_and_chat_are_streamed(http):
    headers = await eval_token(http)
    async with http.stream("GET", "/api/events", headers=headers) as stream:
        lines = stream.aiter_lines()
        assert await anext(lines) == "event: ready"
        await http.post("/api/cart/items", json={"dish_id": "D0001"}, headers=headers)
        preview = (await http.post("/api/orders/preview", headers=headers)).json()
        order = await http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers)
        await http.post(f"/api/orders/{order.json()['order_id']}/cancel", headers=headers)
        async for line in lines:
            if line == "event: order_status":
                break
        assert "CANCELLED" in await anext(lines)

    chat = await http.post("/api/chat", json={"message": "masala dosa"}, headers=headers)
    assert chat.headers["content-type"].startswith("text/event-stream")
    events = [part.split("\n", 1)[0] for part in chat.text.strip().split("\n\n")]
    assert events[0] == "event: start" and events[-1] == "event: done" and "event: preview" in events
