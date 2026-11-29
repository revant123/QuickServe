import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from app.modules.cart.model import MAX_QTY


class LineStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    LIMITED = "LIMITED"  # fewer left than the cart asks for
    OUT_OF_STOCK = "OUT_OF_STOCK"  # none left in this stock cycle
    UNAVAILABLE = "UNAVAILABLE"  # switched off by the restaurant (for now, or for good)


class CartItemAdd(BaseModel):
    menu_item_id: uuid.UUID
    quantity: int = Field(1, ge=1, le=MAX_QTY, description="How many to ADD to what's already in the cart.")
    # The cart holds one restaurant. Adding another restaurant's dish fails with
    # 409 unless the customer agreed to start a new cart.
    replace_restaurant: bool = False


class CartItemUpdate(BaseModel):
    quantity: int = Field(ge=1, le=MAX_QTY, description="The new quantity. To remove a line, DELETE it.")


class GuestLine(BaseModel):
    menu_item_id: uuid.UUID
    quantity: int = Field(ge=1, le=MAX_QTY)


class CartMerge(BaseModel):
    """The cart built before logging in (kept in the browser), to fold into the saved one.

    Only ids and quantities: names and prices from the browser are never trusted."""

    restaurant_id: uuid.UUID
    items: list[GuestLine] = Field(min_length=1, max_length=50)
    # When the saved cart and the guest cart are from different restaurants:
    # ask (change nothing, report the conflict), keep_saved, or use_guest.
    on_conflict: Literal["ask", "keep_saved", "use_guest"] = "ask"


class CartValidate(BaseModel):
    # True once the customer has seen the price-change notices: the new prices
    # become the "price when added", and the notices go away.
    acknowledge_prices: bool = False


class CartRestaurantOut(BaseModel):
    id: uuid.UUID
    name: str
    cuisines: list[str]
    is_open: bool


class CartLineOut(BaseModel):
    id: uuid.UUID
    menu_item_id: uuid.UUID
    name: str
    is_veg: bool
    quantity: int
    unit_price: Decimal = Field(description="The menu's price right now.")
    price_when_added: Decimal
    price_changed: bool
    line_total: Decimal
    status: LineStatus
    available: int | None = Field(description="Units left now; null when the dish isn't stock-tracked.")
    message: str | None = Field(description="What to tell the customer about this line, if anything.")
    added_at: datetime


class CartOut(BaseModel):
    version: int
    restaurant: CartRestaurantOut | None
    items: list[CartLineOut]
    item_count: int = Field(description="Units of every line, orderable or not (the badge).")
    subtotal: Decimal = Field(description="Current prices x quantities of the lines that can be ordered.")
    can_checkout: bool
    problems: list[str] = Field(description="Why checkout is blocked, in order. Empty when it isn't.")
    checked_at: datetime = Field(description="When stock and prices were checked (the database's clock).")


class CartMergeOut(BaseModel):
    cart: CartOut
    conflict: bool = Field(description="True: different restaurants and on_conflict=ask, so nothing changed.")
    saved_restaurant: str | None = None
    guest_restaurant: str | None = None
    combined: list[str] = Field(default_factory=list, description="Dishes in both carts: quantities added up.")
    capped: list[str] = Field(default_factory=list, description=f"Dishes stopped at {MAX_QTY}.")
    skipped: list[str] = Field(default_factory=list, description="Guest lines that couldn't be used, and why.")
