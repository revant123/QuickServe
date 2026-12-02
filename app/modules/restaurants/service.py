import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import Forbidden, NotFound, Unprocessable
from app.database.session import transaction
from app.modules.locations.model import Pincode
from app.modules.restaurants.model import Restaurant
from app.modules.restaurants.schema import LocationUpdate, ProfileUpdate, RestaurantCreate
from app.modules.stores import access
from app.modules.stores.model import StoreManagerAssignment
from app.modules.users.model import Role, User


def create_restaurant(db: Session, data: RestaurantCreate, admin: User) -> Restaurant:
    """Admins only. A new store starts with no manager; an admin assigns one in
    Store Manager Management. Store owners can't create stores, because that would
    let them assign themselves to more stores (privilege escalation)."""
    if admin.role is not Role.ADMIN:
        raise Forbidden("Only admins create stores; an admin then assigns them to a store owner")
    with transaction(db):
        fields = data.model_dump()
        if data.pincode and db.get(Pincode, data.pincode) is None:
            raise Unprocessable(f"{data.pincode} isn't an Indian pincode")
        fields["cuisines"] = ", ".join(fields["cuisines"])  # stored as one text column
        restaurant = Restaurant(**fields)
        db.add(restaurant)
    return restaurant


def get_restaurant(db: Session, restaurant_id: uuid.UUID) -> Restaurant:
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise NotFound("Restaurant not found")
    return restaurant


def list_restaurants(db: Session, limit: int, offset: int) -> list[Restaurant]:
    # LIMIT/OFFSET pagination. Every list endpoint is paginated: an unbounded
    # SELECT is a slow query today and an outage once the table is large.
    stmt = select(Restaurant).where(Restaurant.is_open.is_(True)).order_by(Restaurant.name).limit(limit).offset(offset)
    return list(db.execute(stmt).scalars())


def ensure_can_manage(db: Session, restaurant_id: uuid.UUID, user: User) -> Restaurant:
    """Public interface for other modules: may this user manage this store?

    Being a STORE_OWNER isn't enough: the store must be assigned to you
    (store_manager_assignments) and your account must be ACTIVE. Checking the
    role but forgetting the assignment is one of the most common API security
    bugs: owner A edits owner B's menu just by changing an ID in the URL. OWASP
    lists it as the top API risk (Broken Object Level Authorization).
    """
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise NotFound("Restaurant not found")
    if user.role is Role.ADMIN:
        return restaurant
    if user.role is Role.STORE_OWNER:
        access.ensure_active_owner(db, user)  # suspended/deactivated: told why
        if access.is_assigned(db, restaurant_id, user):
            return restaurant
    raise Forbidden("You can only manage stores assigned to you")


def owns_restaurant(db: Session, restaurant_id: uuid.UUID, user: User) -> bool:
    """An ACTIVE store owner this store is assigned to (admins: use ensure_can_manage)."""
    return access.is_assigned(db, restaurant_id, user)


def set_location(db: Session, restaurant_id: uuid.UUID, data: LocationUpdate, user: User) -> Restaurant:
    with transaction(db):
        restaurant = ensure_can_manage(db, restaurant_id, user)
        for field, value in data.model_dump().items():
            setattr(restaurant, field, value)
    return restaurant


def set_profile(db: Session, restaurant_id: uuid.UUID, data: ProfileUpdate, user: User) -> Restaurant:
    with transaction(db):
        restaurant = ensure_can_manage(db, restaurant_id, user)
        restaurant.cuisines = ", ".join(data.cuisines)
        restaurant.avg_prep_minutes = data.avg_prep_minutes
    return restaurant


def list_mine(db: Session, owner: User) -> list[Restaurant]:
    """The partner app's store picker: the stores assigned to this owner.
    A suspended or deactivated owner gets 403 with the reason, not an empty list."""
    access.ensure_active_owner(db, owner)
    return list(
        db.execute(
            select(Restaurant)
            .join(StoreManagerAssignment, StoreManagerAssignment.store_id == Restaurant.id)
            .where(StoreManagerAssignment.manager_id == owner.id)
            .order_by(Restaurant.name)
        ).scalars()
    )


def set_open(db: Session, restaurant_id: uuid.UUID, is_open: bool, user: User) -> Restaurant:
    """The partner app's "accepting orders" switch, like going offline on Zomato or Swiggy
    when the kitchen is overwhelmed. Closed restaurants drop out of "near me" and refuse
    new orders; orders already placed carry on."""
    with transaction(db):
        restaurant = ensure_can_manage(db, restaurant_id, user)
        restaurant.is_open = is_open
    return restaurant
