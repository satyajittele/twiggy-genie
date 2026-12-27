"""Small HTTP helpers shared by the eval, smoke and try scripts. They use only the public API."""
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).parent.parent


@contextmanager
def target(url: str | None):
    """The given URL or, without one, a throwaway local server with an empty in-memory database."""
    if url:
        yield url.rstrip("/")
        return
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = {**os.environ, "DATABASE_URL": "", "LOCAL_DB_DIR": "memory://", "PORT": str(port)}
    server = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, env=settings, stdout=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):
            try:
                httpx.get(f"{base}/healthz")
                break
            except httpx.TransportError:
                time.sleep(0.2)
        else:
            raise RuntimeError("The local server did not start.")
        yield base
    finally:
        server.terminate()
        server.wait()


class ApiUser:
    """A fresh user on the target server."""

    def __init__(self, base: str, **profile):
        self.http = httpx.Client(base_url=base, timeout=120)
        self.token = self.post("/api/eval/token", profile)["token"]
        self.http.headers["Authorization"] = f"Bearer {self.token}"
        self.conversation_id = None

    def get(self, path: str) -> dict:
        return self._json(self.http.get(path))

    def post(self, path: str, body: dict) -> dict:
        return self._json(self.http.post(path, json=body))

    def _json(self, response: httpx.Response) -> dict:
        if response.is_error:
            raise RuntimeError(f"{response.request.url.path} answered {response.status_code}: {response.text}")
        return response.json()

    def chat(self, message: str) -> dict:
        """Sends one message and collects the whole event stream: {reply, done, events, ms}."""
        started = time.perf_counter()
        response = self.http.post("/api/chat", json={"message": message, "conversation_id": self.conversation_id})
        ms = round((time.perf_counter() - started) * 1000)
        if response.is_error:
            raise RuntimeError(f"chat answered {response.status_code}: {response.text}")
        events = []
        for block in response.text.split("\n\n"):
            if block.startswith("event:"):
                event, data = block.split("\n", 1)
                events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        name, done = events[-1]
        if name != "done":
            raise RuntimeError(f"chat did not finish: {events[-1]}")
        self.conversation_id = done["conversation_id"]
        return {"reply": done["reply"], "done": done, "events": events, "ms": ms}
