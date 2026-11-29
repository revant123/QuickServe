"""The persistent cart: one per customer, kept in PostgreSQL.

Before this module the cart lived only in the browser (localStorage), so it
belonged to a device, not to a person. Now the database is the source of truth
for logged-in customers: the same cart on the phone, the laptop and next week.

A cart is still only a draft. Nothing here reserves stock or fixes a price:
placing the order (orders/service.py) does both, atomically. So adding a dish
never takes it away from another customer, and a cart left for two weeks
can't hold stock hostage.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, Timestamps, UUIDPrimaryKey

# The most of one dish a cart holds. Orders accept up to 50 per line (bulk
# office lunches go through the API); a customer's cart stops at 20.
MAX_QTY = 20


class Cart(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "carts"

    # unique=True: one cart per customer, guaranteed by the database. Two tabs
    # creating "the" cart at the same moment can't end up with two.
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    # One kitchen per order, like Swiggy and Zomato. NULL when the cart is empty.
    restaurant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("restaurants.id"), index=True)
    # Goes up by one on every change. The app ignores any answer older than the
    # cart it already shows, so a slow response can't undo a newer change.
    version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", lazy="raise", cascade="all, delete-orphan", order_by="CartItem.added_at"
    )


class CartItem(UUIDPrimaryKey, Base):
    __tablename__ = "cart_items"

    # No index of its own: the unique index on (cart_id, menu_item_id) below
    # starts with cart_id, so "all lines of this cart" already uses it.
    cart_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"))
    menu_item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("menu_items.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    # The price when the dish went into the cart. Never used to charge (orders
    # always use the menu's price now); only to say "the price changed since you
    # added this". Reset when the customer has seen the new price.
    price_when_added: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    cart: Mapped[Cart] = relationship(back_populates="items", lazy="raise")

    __table_args__ = (
        # The same dish twice in one cart is one line with a bigger quantity.
        UniqueConstraint("cart_id", "menu_item_id", name="uq_cart_items_cart_menu_item"),
        CheckConstraint(f"quantity BETWEEN 1 AND {MAX_QTY}", name="quantity_in_range"),
    )
