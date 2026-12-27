"""Pushes things that happen outside a chat request (order status, a friend adding a dish) to
every open tab of one user. The browser receives them as server-sent events."""
import asyncio
from collections import defaultdict

_listeners: dict[str, set[asyncio.Queue]] = defaultdict(set)


def publish(user_id: str, event: str, data: dict):
    for queue in _listeners.get(user_id, ()):
        queue.put_nowait((event, data))


def subscribe(user_id: str) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue()
    _listeners[user_id].add(queue)
    return queue


def unsubscribe(user_id: str, queue: asyncio.Queue):
    _listeners[user_id].discard(queue)
    if not _listeners[user_id]:
        del _listeners[user_id]
