"""Tests run against the real app: a real HTTP server and a fresh in-memory Postgres. No real LLM."""
import asyncio
import os
import socket

os.environ.update(DATABASE_URL="", LOCAL_DB_DIR="memory://", GENIE_MODE="auto",  # without keys: the rule planner
                  GEMINI_API_KEY="", GROQ_API_KEY="", OPENROUTER_API_KEY="")

import httpx  # noqa: E402  (the settings above must come first)
import pytest_asyncio  # noqa: E402
import uvicorn  # noqa: E402

from app.auth import EvalProfile, create_eval_user  # noqa: E402
from app.db import read_dataset  # noqa: E402

RESTAURANTS = {r["id"]: r for r in read_dataset("restaurants")}
DISHES = {d["id"]: d for d in read_dataset("dishes")}


async def new_user(**profile):
    return await create_eval_user(EvalProfile(**{"budget": 5000, "city": "Bengaluru", **profile}))


def place_of(dish: dict) -> dict:
    return RESTAURANTS[dish["restaurant_id"]]


def pick(test) -> dict:
    """First dish in an open Bengaluru restaurant that satisfies the test."""
    return next(d for d in DISHES.values()
                if place_of(d)["city"] == "Bengaluru" and place_of(d)["is_open"] and test(d))


async def start_server(app) -> tuple[uvicorn.Server, asyncio.Task, str]:
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve([listener]))
    while not server.started:
        assert not task.done(), "the server did not start"
        await asyncio.sleep(0.02)
    return server, task, f"http://127.0.0.1:{listener.getsockname()[1]}"


@pytest_asyncio.fixture(scope="session")
async def base_url():
    """The whole app, started once. Tests that only need the database use it too."""
    from app.main import app
    server, task, url = await start_server(app)
    yield url
    server.should_exit = True
    await task


@pytest_asyncio.fixture
async def http(base_url):
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        yield client
