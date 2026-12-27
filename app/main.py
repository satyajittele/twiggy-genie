"""All HTTP routes: REST API, MCP endpoint, chat stream, live updates and the website."""
import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.routing import Route

from . import auth, commerce, db, mcp_server
from .agent import run_turn
from .auth import Session, require_user, require_website
from .config import MAX_QUANTITY_PER_DISH, ROOT
from .demo import ensure_demo_user, reset_demo
from .errors import AppError
from .events import subscribe, unsubscribe
from .geo import AREAS
from .group import add_as_friend, create_group_link, view_group
from .guardrails import DIETS, TRACKED_ALLERGENS
from .llm import configured_providers
from .models import Cart, Menu, Order, Preview, SearchResult
from .simulator import schedule_order, stop_timers
from .suggestions import suggest

SignedIn = Annotated[Session, Depends(require_user)]
OnWebsite = Annotated[Session, Depends(require_website)]
Quantity = Annotated[int, Field(ge=1, le=MAX_QUANTITY_PER_DISH)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    await ensure_demo_user()
    app.state.mcp = mcp_server.create_http_manager()
    async with app.state.mcp.run():
        yield
    stop_timers()
    await db.close_db()


app = FastAPI(title="Twiggy", version="1.0.0", lifespan=lifespan)


# ---------- helpers ----------
def rate_limit(limit: int, key_of: Callable[[Request], str] | None = None):
    """At most `limit` requests per minute for each key. Kept in memory: one server, soft limit."""
    hits: Counter[str] = Counter()
    window = 0

    async def check(request: Request):
        nonlocal window
        minute = int(time.time() // 60)
        if minute != window:
            window = minute
            hits.clear()
        key = key_of(request) if key_of else request.client.host if request.client else ""
        hits[key] += 1
        if hits[key] > limit:
            raise AppError("RATE_LIMITED", "Too many requests. Please wait a minute.", 429)

    return Depends(check)


def event_stream(events: AsyncIterator[tuple[str, dict]]) -> StreamingResponse:
    """Server-sent events. An empty event name sends a comment that keeps the connection open."""
    async def lines():
        async for event, data in events:
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n" if event else ": ping\n\n"

    return StreamingResponse(lines(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


# HEAD is allowed because many uptime monitors use it.
@app.api_route("/healthz", methods=["GET", "HEAD"])
async def healthz() -> dict:
    """For the host: is the server up? Stays green during a short database problem, so no restart loop."""
    return {"ok": True}


@app.api_route("/healthz/db", methods=["GET", "HEAD"], dependencies=[rate_limit(30)])
async def healthz_db() -> dict:
    """For the uptime monitor: also runs a query, because a free Supabase project without any is paused."""
    await db.fetch("SELECT 1 FROM restaurants LIMIT 1")
    return {"ok": True}


# ---------- accounts ----------
api = APIRouter(prefix="/api")


@api.get("/meta")
async def meta() -> dict:
    providers = configured_providers()
    return {
        "areas": {city: [{"name": area} for area in areas] for city, areas in AREAS.items()},
        "diets": DIETS, "allergens": TRACKED_ALLERGENS, "llm": providers[0].model if providers else None,
    }


@api.post("/eval/token", dependencies=[rate_limit(120)])
async def eval_token(profile: auth.EvalProfile = auth.EvalProfile()) -> dict:
    """Contract for the automated tests: creates a fresh user and returns an MCP bearer token."""
    user = await auth.create_eval_user(profile)
    return {"token": await auth.create_token(user.id, "mcp", auth.EVAL_TOKEN_DAYS)}


@api.post("/auth/signup", status_code=201, dependencies=[rate_limit(10)])
async def signup(form: auth.Signup, response: Response) -> dict:
    user = await auth.signup(form)
    auth.set_session_cookie(response, await auth.create_token(user.id, "session"))
    return {"user": user}


@api.post("/auth/login", dependencies=[rate_limit(10)])
async def login(form: auth.Login, response: Response) -> dict:
    user = await reset_demo(await auth.login(form.email, form.password))
    auth.set_session_cookie(response, await auth.create_token(user.id, "session"))
    return {"user": user}


@api.post("/auth/logout")
async def logout(session: SignedIn, response: Response) -> dict:
    await auth.revoke_token(session.token)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return {"ok": True}


@api.get("/me")
async def me(session: SignedIn) -> dict:
    return {"user": session.user}


@api.put("/profile")
async def update_profile(form: auth.Profile, session: OnWebsite) -> dict:
    return {"user": await auth.update_profile(session.user, form)}


@api.post("/mcp-token")
async def mcp_token(session: OnWebsite) -> dict:
    return {"token": await auth.create_token(session.user.id, "mcp")}


@api.get("/mcp-token")
async def active_mcp_tokens(session: OnWebsite) -> dict:
    return {"active": await auth.count_mcp_tokens(session.user.id)}


@api.delete("/mcp-token")
async def cancel_mcp_tokens(session: OnWebsite) -> dict:
    await auth.revoke_mcp_tokens(session.user.id)
    return {"active": 0}


# ---------- commerce ----------
class AddItem(BaseModel):
    dish_id: str = Field(max_length=20)
    quantity: Quantity = 1
    replace_cart: bool = False


class SetQuantity(BaseModel):
    quantity: int = Field(ge=0, le=MAX_QUANTITY_PER_DISH)


class Confirm(BaseModel):
    confirmation_id: str = Field(max_length=100)


@api.get("/restaurants")
async def restaurants(session: SignedIn, filters: Annotated[commerce.SearchFilters, Query()]) -> SearchResult:
    return await commerce.search_restaurants(session.user, filters)


@api.get("/restaurants/{restaurant_id}/menu")
async def menu(restaurant_id: str, session: SignedIn) -> Menu:
    return await commerce.get_menu(session.user, restaurant_id)


@api.get("/suggestions")
async def suggestions(session: SignedIn) -> dict:
    return await suggest(session.user)


@api.get("/cart")
async def cart(session: SignedIn) -> Cart:
    return await commerce.view_cart(session.user)


@api.post("/cart/items")
async def add_item(item: AddItem, session: SignedIn) -> Cart:
    return await commerce.add_to_cart(session.user, item.dish_id, item.quantity, replace_cart=item.replace_cart)


@api.patch("/cart/items/{dish_id}")
async def set_quantity(dish_id: str, change: SetQuantity, session: SignedIn) -> Cart:
    return await commerce.update_cart_item(session.user, dish_id, change.quantity)


@api.post("/orders/preview")
async def preview(session: SignedIn) -> Preview:
    return await commerce.preview_order(session.user)


@api.post("/orders", status_code=201)
async def place_order(confirm: Confirm, session: SignedIn) -> Order:
    return await commerce.place_order(session.user, confirm.confirmation_id)


@api.get("/orders")
async def orders(session: SignedIn) -> dict:
    return {"orders": await commerce.list_orders(session.user)}


@api.get("/orders/{order_id}")
async def order(order_id: str, session: SignedIn) -> Order:
    return await commerce.track_order(session.user, order_id)


@api.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str, session: SignedIn) -> Order:
    return await commerce.cancel_order(session.user, order_id)


# ---------- group orders: friends need the link, not an account ----------
class FriendItem(BaseModel):
    model_config = {"str_strip_whitespace": True}
    name: str = Field(min_length=1, max_length=30)
    dish_id: str = Field(max_length=20)
    quantity: Quantity = 1


@api.post("/group", status_code=201)
async def start_group(session: SignedIn) -> dict:
    return await create_group_link(session.user)


@api.get("/group/{code}", dependencies=[rate_limit(120)])
async def group(code: str) -> dict:
    return await view_group(code)


@api.post("/group/{code}/items", dependencies=[rate_limit(30)])
async def add_group_item(code: str, item: FriendItem) -> dict:
    return await add_as_friend(code, item.name, item.dish_id, item.quantity)


# ---------- live updates ----------
@api.get("/events")
async def events(session: SignedIn) -> StreamingResponse:
    user_id = session.user.id
    # After a restart the timers are gone, so set them again for orders still on their way.
    active = await db.fetch(
        "SELECT id, placed_at FROM orders WHERE user_id = $1 AND status NOT IN ('DELIVERED', 'CANCELLED')", user_id)

    async def stream():
        queue = subscribe(user_id)
        try:
            yield "ready", {}
            for row in active:
                schedule_order(row["id"], row["placed_at"])
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=25)
                except TimeoutError:
                    yield "", {}
        finally:
            unsubscribe(user_id, queue)

    return event_stream(stream())


# ---------- Genie ----------
class ChatMessage(BaseModel):
    model_config = {"str_strip_whitespace": True}
    message: str = Field(min_length=1, max_length=1000)
    conversation_id: UUID | None = None


def _who(request: Request) -> str:
    return request.headers.get("authorization") or request.cookies.get(auth.SESSION_COOKIE) or ""


_turns: set[asyncio.Task] = set()  # keeps a reference, so running turns are not garbage collected


@api.post("/chat", dependencies=[rate_limit(30, _who)])
async def chat(body: ChatMessage, session: SignedIn) -> StreamingResponse:
    queue: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            conversation_id = str(body.conversation_id) if body.conversation_id else None
            await run_turn(session.user, body.message, conversation_id, lambda event, data: queue.put_nowait((event, data)))
        except AppError as error:  # the stream has started, so errors are reported inside it
            queue.put_nowait(("error", {"message": error.message}))
        except Exception:
            logging.exception("Chat failed")
            queue.put_nowait(("error", {"message": "Something went wrong. Please try again."}))
        queue.put_nowait(None)

    # A task of its own: closing the tab must not stop a turn halfway through a cart change.
    task = asyncio.create_task(work())
    _turns.add(task)
    task.add_done_callback(_turns.discard)

    async def stream():
        while event := await queue.get():
            yield event

    return event_stream(stream())


@api.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def unknown(path: str):
    raise AppError("NOT_FOUND", "No such endpoint.", 404)


app.include_router(api)


# ---------- MCP ----------
class McpEndpoint:
    """POST /mcp. Accepts only a bearer token, so a browser cookie can never drive it."""

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        if request.method == "OPTIONS":
            return await Response(status_code=204)(scope, receive, send)
        if request.method != "POST":
            error = {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Stateless server: use POST."}}
            return await JSONResponse(error, 405, {"Allow": "POST"})(scope, receive, send)
        session = await auth.session_for(auth.bearer_token(request))
        mcp_server.current_user.set(session.user)
        await app.state.mcp.handle_request(scope, receive, send)


app.router.routes += [Route("/mcp", McpEndpoint()), Route("/mcp/", McpEndpoint())]


# ---------- website ----------
WEB = ROOT / "dist"
if WEB.exists():
    @app.get("/g/{code}", include_in_schema=False)
    async def group_page(code: str) -> FileResponse:
        return FileResponse(WEB / "index.html")

    app.mount("/", StaticFiles(directory=WEB, html=True))


# ---------- errors ----------
@app.exception_handler(AppError)
async def on_app_error(_request: Request, error: AppError) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Bearer realm="twiggy"'} if error.status == 401 else None
    return JSONResponse(error.to_dict(), error.status, headers)


@app.exception_handler(RequestValidationError)
async def on_invalid_input(_request: Request, error: RequestValidationError) -> JSONResponse:
    problems = [f"{'.'.join(str(part) for part in e['loc'][1:]) or 'body'}: {e['msg'].removeprefix('Value error, ')}"
                for e in error.errors()]
    return JSONResponse(AppError("INVALID_INPUT", "; ".join(problems)).to_dict(), 400)


@app.exception_handler(Exception)
async def on_crash(_request: Request, _error: Exception) -> JSONResponse:
    return JSONResponse(AppError("INTERNAL", "Something went wrong.").to_dict(), 500)


# ---------- headers and size limit ----------
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin"}
MCP_CORS_HEADERS = {  # browser-based MCP clients need CORS. Safe, because /mcp ignores cookies.
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Protocol-Version, Mcp-Session-Id",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
}
MAX_BODY_BYTES = 100_000


class HeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        extra = SECURITY_HEADERS | (MCP_CORS_HEADERS if scope["path"].startswith("/mcp") else {})

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *((k.lower().encode(), v.encode()) for k, v in extra.items())]
            await send(message)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            error = AppError("TOO_LARGE", "The request body is too large.", 413)
            return await JSONResponse(error.to_dict(), 413)(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)


app.add_middleware(HeadersMiddleware)
