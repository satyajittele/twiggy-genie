"""Group orders: the host shares a link, friends add dishes to the host's cart without an account.

Friends go through add_to_cart() as the host, so the host's diet and allergens still apply.
Only the host can order, and a dish added after the preview invalidates the confirmation.
"""
import secrets
from datetime import UTC, datetime, timedelta

from . import db
from .auth import to_user
from .commerce import add_to_cart, get_menu, view_cart
from .errors import AppError
from .events import publish
from .models import User

LINK_HOURS = 3


async def create_group_link(host: User) -> dict:
    if not (await view_cart(host)).restaurant:
        raise AppError("CART_EMPTY", "Add a dish first, so your friends know which restaurant it is.", 409)
    code = secrets.token_urlsafe(9)
    expires_at = datetime.now(UTC) + timedelta(hours=LINK_HOURS)
    await db.fetch("INSERT INTO group_links (code, user_id, expires_at) VALUES ($1, $2, $3)", code, host.id, expires_at)
    return {"code": code, "path": f"/g/{code}", "expires_at": expires_at.isoformat()}


async def _host_of(code: str) -> User:
    rows = await db.fetch(
        "SELECT u.* FROM group_links g JOIN users u ON u.id = g.user_id WHERE g.code = $1 AND g.expires_at > now()", code)
    if not rows:
        raise AppError("LINK_EXPIRED", "This group order link is invalid or has expired.", 404)
    return to_user(rows[0])


async def view_group(code: str) -> dict:
    """What a friend may see: the menu and the cart. Not the host's address, budget or allergens."""
    host = await _host_of(code)
    cart = await view_cart(host)
    if not cart.restaurant:
        raise AppError("ORDER_CLOSED", f"{host.name.split()[0]}'s group order is closed.", 409)
    menu = await get_menu(host, cart.restaurant.restaurant_id)
    shown = {"dish_id", "name", "price", "veg_type", "spice_level", "allergens"}
    return {
        "host": host.name.split()[0],
        "restaurant": menu.restaurant.name,
        "dishes": [dish.model_dump(include=shown) for dish in menu.dishes if dish.allowed],
        "items": [item.model_dump(include={"name", "quantity", "added_by"}) for item in cart.items],
    }


async def add_as_friend(code: str, friend: str, dish_id: str, quantity: int) -> dict:
    host = await _host_of(code)
    if not (await view_cart(host)).restaurant:
        raise AppError("ORDER_CLOSED", "This group order is closed.", 409)
    cart = await add_to_cart(host, dish_id, quantity, added_by=friend)
    publish(host.id, "cart", cart.model_dump())
    return await view_group(code)
