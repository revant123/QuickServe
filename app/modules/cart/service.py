"""Cart rules: who may change which cart, and what the customer must be told.

Two ideas carry the whole module:

1. Every change locks the customer's cart row first (SELECT ... FOR UPDATE).
   Two tabs, or a phone and a laptop, changing the same cart at the same
   moment take turns, so "+1" from each always ends as +2, never +1.
2. The cart never trusts what it stored. Every read checks each line against
   the menu as it is NOW: switched off, sold out, fewer left, a new price. The
   line stays in the cart with a status and a message; nothing is deleted
   behind the customer's back.

Nothing here reserves stock. Placing the order does that, in one conditional
UPDATE per dish (menu/repository.py), and it's the only check that counts.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.exceptions import CartRestaurantConflict, Forbidden, NotFound, OutOfStock, Unprocessable
from app.core.money import rupees
from app.database.session import transaction
from app.modules.cart.model import MAX_QTY, Cart, CartItem
from app.modules.cart.schema import (
    CartItemAdd,
    CartLineOut,
    CartMerge,
    CartMergeOut,
    CartOut,
    CartRestaurantOut,
    LineStatus,
)
from app.modules.menu.model import MenuItem
from app.modules.menu.repository import db_now
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

ORDERABLE = {LineStatus.AVAILABLE}


def _require_customer(user: User) -> None:
    if user.role is not Role.CUSTOMER:
        raise Forbidden("Only customer accounts have a cart")


def _lock_cart(db: Session, user: User) -> Cart:
    """The customer's cart, created if needed, and locked until the transaction ends.

    INSERT ... ON CONFLICT DO NOTHING, then SELECT ... FOR UPDATE: if two requests
    create the first cart at once, the unique index on user_id lets one INSERT
    win and the other do nothing, and both then lock the same row."""
    db.execute(insert(Cart).values(id=uuid.uuid4(), user_id=user.id).on_conflict_do_nothing(index_elements=["user_id"]))
    return db.execute(select(Cart).where(Cart.user_id == user.id).with_for_update()).scalar_one()


def _lines(db: Session, cart: Cart) -> dict[uuid.UUID, CartItem]:
    rows = db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars()
    return {line.menu_item_id: line for line in rows}


def _line_in_cart(db: Session, cart: Cart, line_id: uuid.UUID) -> CartItem:
    # Looked up WITHIN this customer's cart: another customer's line id is
    # simply "not found", which also doesn't reveal that it exists.
    line = db.execute(select(CartItem).where(CartItem.id == line_id, CartItem.cart_id == cart.id)).scalar_one_or_none()
    if line is None:
        raise NotFound("This dish isn't in your cart")
    return line


def _status(item: MenuItem, qty: int, now: datetime) -> tuple[LineStatus, str | None]:
    if not item.switched_on_at(now):
        if item.unavailable_until is not None:
            return LineStatus.UNAVAILABLE, "The restaurant has paused this dish for a while."
        return LineStatus.UNAVAILABLE, "The restaurant has taken this dish off the menu for now."
    left = item.available
    if left is not None and left <= 0:
        return LineStatus.OUT_OF_STOCK, "Sold out. Remove it to order the rest of your cart."
    if left is not None and left < qty:
        return LineStatus.LIMITED, f"Only {left} left. Change the quantity to {left} or fewer to order."
    return LineStatus.AVAILABLE, None


def _check_orderable(item: MenuItem, qty: int, now: datetime) -> None:
    """For a customer's own change (add, increase): refuse what couldn't be ordered."""
    if qty > MAX_QTY:
        raise Unprocessable(f"At most {MAX_QTY} of one dish per cart")
    status, _ = _status(item, qty, now)
    if status is LineStatus.UNAVAILABLE:
        raise OutOfStock(f"{item.name} is unavailable right now")
    if status is not LineStatus.AVAILABLE:
        raise OutOfStock(f"Only {max(item.available or 0, 0)} left of {item.name}, you asked for {qty}")


def _empty(now: datetime, version: int = 0) -> CartOut:
    return CartOut(
        version=version,
        restaurant=None,
        items=[],
        item_count=0,
        subtotal=Decimal("0.00"),
        can_checkout=False,
        problems=[],
        checked_at=now,
    )


def _view(db: Session, cart: Cart | None, now: datetime) -> CartOut:
    """The cart, re-checked against the menu as it is now. One query for all lines."""
    if cart is None:
        return _empty(now)
    db.flush()
    rows = db.execute(
        select(CartItem, MenuItem)
        .join(MenuItem, MenuItem.id == CartItem.menu_item_id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.added_at, CartItem.id)
    ).all()
    if not rows:
        return _empty(now, cart.version)
    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None

    items: list[CartLineOut] = []
    problems: list[str] = []
    subtotal = Decimal("0")
    count = 0
    for line, item in rows:
        status, message = _status(item, line.quantity, now)
        changed = line.price_when_added != item.price
        if changed:
            note = f"Price changed from Rs {line.price_when_added} to Rs {item.price} since you added it."
            message = f"{message} {note}" if message else note
        if status in ORDERABLE:
            subtotal += item.price * line.quantity
        else:
            problems.append(f"{item.name}: {message}")
        count += line.quantity
        items.append(
            CartLineOut(
                id=line.id,
                menu_item_id=item.id,
                name=item.name,
                is_veg=item.is_veg,
                quantity=line.quantity,
                unit_price=item.price,
                price_when_added=line.price_when_added,
                price_changed=changed,
                line_total=rupees(item.price * line.quantity),
                status=status,
                available=item.available,
                message=message,
                added_at=line.added_at,
            )
        )
    if restaurant is not None and not restaurant.is_open:
        problems.insert(0, f"{restaurant.name} isn't taking orders right now.")
    return CartOut(
        version=cart.version,
        restaurant=CartRestaurantOut(
            id=restaurant.id,
            name=restaurant.name,
            cuisines=[c.strip() for c in restaurant.cuisines.split(",") if c.strip()],
            is_open=restaurant.is_open,
        )
        if restaurant
        else None,
        items=items,
        item_count=count,
        subtotal=rupees(subtotal),
        can_checkout=not problems,
        problems=problems,
        checked_at=now,
    )


def _touch(cart: Cart, lines_left: bool) -> None:
    cart.version += 1
    if not lines_left:
        cart.restaurant_id = None


# ---------- Reads ----------


def get_cart(db: Session, user: User) -> CartOut:
    """Read-only: a customer without a cart gets an empty one, and no row is created."""
    _require_customer(user)
    with transaction(db):
        cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
        return _view(db, cart, db_now(db))


def validate(db: Session, user: User, acknowledge_prices: bool = False) -> CartOut:
    """Check stock and prices now (the checkout page calls this on the way in).

    acknowledge_prices: the customer has seen the new prices, so they become the
    reference and the "price changed" notices go away."""
    if not acknowledge_prices:
        return get_cart(db, user)
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        rows = db.execute(
            select(CartItem, MenuItem)
            .join(MenuItem, MenuItem.id == CartItem.menu_item_id)
            .where(CartItem.cart_id == cart.id)
        ).all()
        changed = [(line, item) for line, item in rows if line.price_when_added != item.price]
        for line, item in changed:
            line.price_when_added = item.price
        if changed:
            cart.version += 1
        return _view(db, cart, db_now(db))


# ---------- Changes ----------


def add_item(db: Session, user: User, data: CartItemAdd) -> CartOut:
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        now = db_now(db)
        item = db.get(MenuItem, data.menu_item_id)
        if item is None:
            raise NotFound("Menu item not found")
        lines = _lines(db, cart)
        if lines and cart.restaurant_id != item.restaurant_id:
            if not data.replace_restaurant:
                current = db.get(Restaurant, cart.restaurant_id)
                name = current.name if current else "another restaurant"
                raise CartRestaurantConflict(
                    f"Your cart has dishes from {name}. Start a new cart to add this one.", cart.restaurant_id, name
                )
            for line in lines.values():
                db.delete(line)
            lines = {}
        existing = lines.get(item.id)
        new_qty = (existing.quantity if existing else 0) + data.quantity
        _check_orderable(item, new_qty, now)
        if existing:
            existing.quantity = new_qty
        else:
            db.add(CartItem(cart_id=cart.id, menu_item_id=item.id, quantity=new_qty, price_when_added=item.price))
        cart.restaurant_id = item.restaurant_id
        _touch(cart, lines_left=True)
        return _view(db, cart, now)


def set_quantity(db: Session, user: User, line_id: uuid.UUID, quantity: int) -> CartOut:
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        now = db_now(db)
        line = _line_in_cart(db, cart, line_id)
        if quantity > line.quantity:  # fewer is always allowed, even for a sold-out dish
            _check_orderable(db.get(MenuItem, line.menu_item_id), quantity, now)
        line.quantity = quantity
        _touch(cart, lines_left=True)
        return _view(db, cart, now)


def remove_line(db: Session, user: User, line_id: uuid.UUID) -> CartOut:
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        db.delete(_line_in_cart(db, cart, line_id))
        db.flush()
        _touch(cart, lines_left=bool(_lines(db, cart)))
        return _view(db, cart, db_now(db))


def clear(db: Session, user: User) -> CartOut:
    """Empty the cart. The cart row stays (it's the customer's, with its version)."""
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        _touch(cart, lines_left=False)
        return _view(db, cart, db_now(db))


def merge(db: Session, user: User, data: CartMerge) -> CartMergeOut:
    """Fold the cart built before logging in into the saved one, losing neither.

    Same restaurant (or an empty saved cart): quantities of the same dish add
    up, stopped at MAX_QTY. Lines that the stock can't cover are KEPT and shown
    as limited or sold out, like any other line.
    Different restaurants: by default nothing changes and the answer says so,
    so the app can ask which cart to keep (on_conflict=keep_saved / use_guest)."""
    _require_customer(user)
    with transaction(db):
        cart = _lock_cart(db, user)
        now = db_now(db)
        lines = _lines(db, cart)

        wanted: dict[uuid.UUID, int] = {}
        for g in data.items:  # the same dish twice from the browser is one line
            wanted[g.menu_item_id] = wanted.get(g.menu_item_id, 0) + g.quantity
        found = {m.id: m for m in db.execute(select(MenuItem).where(MenuItem.id.in_(wanted))).scalars()}
        guest_restaurant = db.get(Restaurant, data.restaurant_id)
        skipped: list[str] = []
        usable: dict[uuid.UUID, int] = {}
        for item_id, qty in wanted.items():
            item = found.get(item_id)
            if item is None or guest_restaurant is None:
                skipped.append("A dish that's no longer on the menu")
            elif item.restaurant_id != data.restaurant_id:
                skipped.append(f"{item.name} (from a different restaurant than the rest)")
            else:
                usable[item_id] = qty
        if not usable:
            return CartMergeOut(cart=_view(db, cart, now), conflict=False, skipped=skipped)

        saved_restaurant_id = cart.restaurant_id if lines else None
        if saved_restaurant_id is not None and saved_restaurant_id != data.restaurant_id:
            saved = db.get(Restaurant, saved_restaurant_id)
            names = {"saved_restaurant": saved.name if saved else None, "guest_restaurant": guest_restaurant.name}
            if data.on_conflict == "ask":
                return CartMergeOut(cart=_view(db, cart, now), conflict=True, skipped=skipped, **names)
            if data.on_conflict == "keep_saved":
                return CartMergeOut(cart=_view(db, cart, now), conflict=False, skipped=skipped, **names)
            for line in lines.values():  # use_guest
                db.delete(line)
            lines = {}

        combined: list[str] = []
        capped: list[str] = []
        for item_id, qty in usable.items():
            item = found[item_id]
            line = lines.get(item_id)
            total = (line.quantity if line else 0) + qty
            if line:
                combined.append(item.name)
            if total > MAX_QTY:
                capped.append(item.name)
                total = MAX_QTY
            if line:
                line.quantity = total
            else:
                db.add(CartItem(cart_id=cart.id, menu_item_id=item_id, quantity=total, price_when_added=item.price))
        cart.restaurant_id = data.restaurant_id
        _touch(cart, lines_left=True)
        return CartMergeOut(
            cart=_view(db, cart, now),
            conflict=False,
            combined=combined,
            capped=capped,
            skipped=skipped,
            guest_restaurant=guest_restaurant.name,
        )


# ---------- Called by the orders module ----------


def remove_ordered(db: Session, customer_id: uuid.UUID, menu_item_ids: list[uuid.UUID]) -> None:
    """Take the dishes just ordered out of the customer's cart.

    Runs INSIDE place_order's transaction: the order exists if and only if
    these lines are gone, so a crash can't leave both an order and a cart
    that would order the same food again."""
    cart = db.execute(select(Cart).where(Cart.user_id == customer_id).with_for_update()).scalar_one_or_none()
    if cart is None:
        return
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id, CartItem.menu_item_id.in_(menu_item_ids)))
    _touch(cart, lines_left=bool(_lines(db, cart)))
