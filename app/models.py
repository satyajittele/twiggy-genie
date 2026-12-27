"""The shapes of everything we return. MCP publishes them as each tool's output schema."""
from typing import Literal

from pydantic import BaseModel, Field

OrderStatus = Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class User(BaseModel):
    id: str
    email: str | None
    name: str
    city: str
    address: str
    lat: float
    lng: float
    diet: str
    allergens: list[str]
    budget: int


class Dish(BaseModel):
    dish_id: str
    name: str
    price: int = Field(description="Rupees, all inclusive")
    veg_type: str
    jain_friendly: bool
    spice_level: int = Field(description="0 (none) to 5 (very hot)")
    allergens: list[str]
    prep_minutes: int
    rating: float
    eta_minutes: int = Field(description="Prep time + travel time to the user")
    allowed: bool = Field(description="False when this user's diet or allergens forbid the dish")
    blocked_reasons: list[str]


class Restaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    description: str
    content_flagged: bool = Field(description="The original description looked unsafe and was withheld")
    rating: float
    price_band: int
    open_hours: str
    is_open: bool
    distance_km: float


class SearchHit(Restaurant):
    eta_minutes: int
    matching_dishes: list[Dish]


class BlockedMatch(BaseModel):
    name: str
    reasons: list[str]


class Option(BaseModel):
    """A dish that can be offered to the user as it is."""
    dish_id: str
    name: str
    price: int
    restaurant: str
    restaurant_id: str
    eta_minutes: int


class SearchResult(BaseModel):
    total_matches: int
    restaurants: list[SearchHit]
    blocked_matches: list[BlockedMatch] = Field(description="Dishes that match but are unsafe for this user")
    alternatives: list[Option] = Field(description="Only when nothing matches: the closest safe dishes")


class Menu(BaseModel):
    restaurant: Restaurant
    delivers_to_you: bool
    dishes: list[Dish]


class RestaurantRef(BaseModel):
    restaurant_id: str
    name: str


class CartItem(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str
    spice_level: int
    allergens: list[str]
    added_by: str = Field(description="Empty for the user, or the name of a friend in a group order")


class Cart(BaseModel):
    restaurant: RestaurantRef | None
    items: list[CartItem]
    total: int
    budget: int
    over_budget: bool
    eta_minutes: int | None
    warnings: list[str]


class Preview(Cart):
    confirmation_id: str
    expires_at: str
    address: str
    requires_second_confirmation: bool
    second_confirmation_reasons: list[str]
    next_step: str


class OrderItem(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    added_by: str


class OrderEvent(BaseModel):
    status: OrderStatus
    at: str


class Order(BaseModel):
    order_id: str
    status: OrderStatus
    restaurant: RestaurantRef
    items: list[OrderItem]
    total: int
    eta_minutes: int
    address: str
    placed_at: str
    history: list[OrderEvent]
    can_cancel: bool


class UsualDish(BaseModel):
    dish_id: str
    name: str
    price: int
    times_ordered: int
    typical_quantity: int


class UsualOrder(BaseModel):
    found: bool
    restaurant: RestaurantRef | None = None
    dishes: list[UsualDish] = []
