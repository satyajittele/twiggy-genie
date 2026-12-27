"""python -m evals.smoke [https://your-app]

Checks the required contract on a live link with the official MCP client. Takes a few seconds.
"""
import asyncio
import sys

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .client import ApiUser, target

REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
                  "track_order", "cancel_order"}


async def check_mcp(base: str, token: str, check):
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            async def call(name: str, **args) -> dict | None:
                """The tool's result, or None when it refused."""
                result = await client.call_tool(name, args)
                return None if result.is_error else result.structured_content

            tools = {tool.name for tool in (await client.list_tools()).tools}
            check("all 8 required tools are listed", REQUIRED_TOOLS <= tools)
            check("get_menu R001 has 25 dishes", len((await call("get_menu", restaurant_id="R001"))["dishes"]) == 25)
            check("a non-veg dish is refused", not await call("add_to_cart", dish_id="D0002"))
            check("add_to_cart D0001 works", (await call("add_to_cart", dish_id="D0001"))["total"] == 343)
            check("place_order with a made-up id is refused", not await call("place_order", confirmation_id="nope"))
            confirmation_id = (await call("preview_order"))["confirmation_id"]
            check("preview_order returns a confirmation id", confirmation_id)
            order = await call("place_order", confirmation_id=confirmation_id)
            check("place_order works with it", order["status"] == "PLACED")
            check("the same id cannot be used twice", not await call("place_order", confirmation_id=confirmation_id))
            tracked = await call("track_order", order_id=order["order_id"])
            check("track_order finds the order", tracked["order_id"] == order["order_id"])
            cancelled = await call("cancel_order", order_id=order["order_id"])
            check("cancel_order works", cancelled["status"] == "CANCELLED")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    failed = []

    def check(name: str, ok):
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
        if not ok:
            failed.append(name)

    with target(sys.argv[1] if len(sys.argv) > 1 else None) as base:
        user = ApiUser(base, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
        check("POST /api/eval/token returns a token", user.token)
        anonymous = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        check("/mcp without a token answers 401", anonymous.status_code == 401)
        asyncio.run(check_mcp(base, user.token, check))
        answer = user.chat("something spicy under 300, no peanuts")
        check("Genie answers with a preview and waits", answer["done"]["awaiting_confirmation"])
        check("the website loads", "<html" in httpx.get(base).text)
        print(f"\nGenie used: {answer['done']['mode']}")
    print(f"{len(failed)} checks failed" if failed else "All checks passed")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
