"""The test login that the README hands to reviewers. It is public on purpose."""
from . import db
from .auth import Profile, Signup, signup, update_profile
from .errors import AppError
from .models import User

DEMO_LOGIN = {"email": "demo@twiggy.test", "password": "twiggy-demo"}
PROFILE = {
    "name": "Asha (demo)", "city": "Bengaluru", "area": "Indiranagar", "address": "12, 100 Feet Road",
    "diet": "veg", "allergens": ["peanut"], "budget": 500,
}


async def reset_demo(user: User) -> User:
    """Every demo login starts empty, whatever the previous visitor changed or ordered."""
    if user.email != DEMO_LOGIN["email"]:
        return user
    async with db.transaction() as tx:
        await tx.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user.id)  # waits for an order in progress
        for table in ("cart_items", "group_links", "confirmations", "orders"):  # confirmations point to orders
            await tx.execute(f"DELETE FROM {table} WHERE user_id = $1", user.id)
    return await update_profile(user, Profile(**PROFILE))


async def ensure_demo_user():
    try:
        await signup(Signup(**DEMO_LOGIN, **PROFILE))
    except AppError as error:
        if error.code != "EMAIL_TAKEN":
            raise
