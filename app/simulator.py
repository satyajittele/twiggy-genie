"""Order-status simulator.

The status is derived from how long ago the order was placed, so it is always right even if the
server slept or restarted. Timers only exist to push updates to open chats on time.
"""
import asyncio
import logging
from datetime import UTC, datetime, timedelta

from . import db
from .config import SIMULATOR
from .events import publish

LIFECYCLE = list(SIMULATOR)  # PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED
_running: set[asyncio.Task] = set()  # keeps a reference, so tasks are not garbage collected


def status_after(seconds: float) -> str:
    """The stage an order should have reached after this many seconds."""
    return [stage for stage in LIFECYCLE if seconds >= SIMULATOR[stage]][-1] if seconds >= 0 else "PLACED"


async def advance_order(order_id: str):
    """Moves an order through every stage that is due. Safe to call at any time, any number of times."""
    async with db.transaction() as tx:
        order = await tx.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
        if order is None or order["status"] in ("CANCELLED", "DELIVERED"):
            return
        target = status_after((datetime.now(UTC) - order["placed_at"]).total_seconds())
        due = LIFECYCLE[LIFECYCLE.index(order["status"]) + 1: LIFECYCLE.index(target) + 1]
        for stage in due:
            await tx.execute(
                "INSERT INTO order_events (order_id, status, at) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                order_id, stage, order["placed_at"] + timedelta(seconds=SIMULATOR[stage]))
        if due:
            await tx.execute("UPDATE orders SET status = $2 WHERE id = $1", order_id, target)
    # After the commit, so nobody is told about a change that was rolled back.
    for stage in due:
        publish(order["user_id"], "order_status", {"order_id": order_id, "status": stage})


def schedule_order(order_id: str, placed_at: datetime | None = None):
    """Advances the order at each stage boundary, which pushes the change to anyone listening."""
    age = (datetime.now(UTC) - placed_at).total_seconds() if placed_at else 0

    async def run():
        waited = age
        for stage in LIFECYCLE[1:]:
            wait = SIMULATOR[stage] - waited
            if wait <= 0:
                continue  # already due: advance_order() catches up on the next read
            await asyncio.sleep(wait + 0.05)
            waited = SIMULATOR[stage]
            try:
                await advance_order(order_id)
            except Exception as error:
                logging.error("Simulator: %s", error)

    task = asyncio.create_task(run())
    _running.add(task)
    task.add_done_callback(_running.discard)


def stop_timers():
    for task in _running:
        task.cancel()
