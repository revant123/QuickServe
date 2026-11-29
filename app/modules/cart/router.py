"""The cart API (customers only). Every route works on the caller's own cart:
there is no cart id in any URL, so there is no other customer's cart to ask for."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import require_roles
from app.modules.cart import service
from app.modules.cart.schema import CartItemAdd, CartItemUpdate, CartMerge, CartMergeOut, CartOut, CartValidate
from app.modules.users.model import Role, User

router = APIRouter(prefix="/cart", tags=["cart"])
customer = require_roles(Role.CUSTOMER)


@router.get("", response_model=CartOut)
def get_cart(db: Session = Depends(get_db), user: User = Depends(customer)):
    """Your cart, with every line checked against the menu right now (stock, switches, prices)."""
    return service.get_cart(db, user)


@router.post("/items", response_model=CartOut)
def add_item(body: CartItemAdd, db: Session = Depends(get_db), user: User = Depends(customer)):
    """Add `quantity` of a dish (added to what's there). Nothing is reserved:
    409 if it can't be ordered right now, or if the cart holds another restaurant."""
    return service.add_item(db, user, body)


@router.patch("/items/{item_id}", response_model=CartOut)
def update_item(
    item_id: uuid.UUID, body: CartItemUpdate, db: Session = Depends(get_db), user: User = Depends(customer)
):
    """Set a line's quantity. Lowering always works; raising checks the stock."""
    return service.set_quantity(db, user, item_id, body.quantity)


@router.delete("/items/{item_id}", response_model=CartOut)
def remove_item(item_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(customer)):
    return service.remove_line(db, user, item_id)


@router.delete("", response_model=CartOut)
def clear_cart(db: Session = Depends(get_db), user: User = Depends(customer)):
    """Empty the cart. Logging out does NOT do this: the cart waits for you."""
    return service.clear(db, user)


@router.post("/merge", response_model=CartMergeOut)
def merge_guest_cart(body: CartMerge, db: Session = Depends(get_db), user: User = Depends(customer)):
    """Right after logging in: fold the cart built as a guest into the saved one."""
    return service.merge(db, user, body)


@router.post("/validate", response_model=CartOut)
def validate_cart(body: CartValidate, db: Session = Depends(get_db), user: User = Depends(customer)):
    """Check stock and prices now (on the way into checkout). With
    acknowledge_prices=true, the new prices stop being flagged as changed."""
    return service.validate(db, user, body.acknowledge_prices)
