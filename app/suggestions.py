"""Suggestions for an empty chat: the user's usual, then dishes that suit the time of day."""
from datetime import datetime
from zoneinfo import ZoneInfo

from .commerce import SearchFilters, get_usual_order, option_from, search_restaurants
from .models import User

INDIA = ZoneInfo("Asia/Kolkata")
MEALS = [  # (before this hour, label, kind of dish)
    (5, "Late-night bite", "snack"),
    (11, "Breakfast", "breakfast"),
    (16, "Lunch", "main"),
    (19, "Evening snack", "snack"),
    (24, "Dinner", "main"),
]


def meal_at(hour: int) -> tuple[str, str]:
    return next((label, kind) for until, label, kind in MEALS if hour < until)


async def suggest(user: User) -> dict:
    label, kind = meal_at(datetime.now(INDIA).hour)
    usual = await get_usual_order(user)
    found = await search_restaurants(user, SearchFilters(dish_type=kind, max_price=user.budget, limit=3))
    return {
        "meal": label,
        "usual": {"restaurant": usual.restaurant.name, "dish": usual.dishes[0].name} if usual.found else None,
        "dishes": [option_from(hit) for hit in found.restaurants],
    }
