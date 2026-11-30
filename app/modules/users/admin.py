"""Admins switch an account between customer and rider.

Why only those two: they're the self-service kinds of account (anyone can sign
up as either). Making someone a restaurant owner means giving them a
restaurant, and making someone an admin hands over every power on this page;
neither belongs behind one button. An admin can't change their own account.

A role is checked against the database on every request (auth/dependencies.py),
so the change applies from the person's next request: no new login needed.

The rules that keep a switch from stranding anything:
  - customer -> rider: refused while they have an order in progress. Order
    tracking, payment and cancelling are customer-only, so they'd lose sight
    of food they've paid for.
  - rider -> customer: refused while they're carrying a delivery. Otherwise
    they go offline first, which lapses any open offer (as going offline does),
    so no batch waits for someone who can no longer take it.
Every switch is written to role_changes, in the same transaction as the change.
"""

import logging
import uuid

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import Conflict, NotFound
from app.core.logging import log_event
from app.database.session import transaction
from app.modules.delivery.model import AssignmentStatus, RiderAssignment, RiderProfile, RiderStatusChange
from app.modules.delivery.riders import profile_for, set_status
from app.modules.delivery.schema import RiderStatusIn
from app.modules.orders.dispatch import ACTIVE
from app.modules.orders.model import Order, OrderStatus
from app.modules.users.model import Role, RoleChange, User
from app.modules.users.schema import AdminUserOut

log = logging.getLogger("quickserve.admin")

SWITCHABLE = (Role.CUSTOMER, Role.RIDER)
# A customer's order that isn't finished yet (PLACED is still waiting for payment).
IN_PROGRESS = (OrderStatus.PLACED, OrderStatus.PAID, *ACTIVE)


def _escape_like(text: str) -> str:
    """Search text is matched literally: % and _ typed by the admin aren't wildcards."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _out(db: Session, users: list[User]) -> list[AdminUserOut]:
    online = set(
        db.execute(
            select(RiderProfile.user_id).where(
                RiderProfile.user_id.in_([u.id for u in users]), RiderProfile.is_online.is_(True)
            )
        ).scalars()
    )
    return [
        AdminUserOut(
            id=u.id,
            name=u.name,
            email=u.email,
            role=u.role,
            created_at=u.created_at,
            rider_online=u.id in online if u.role is Role.RIDER else None,
        )
        for u in users
    ]


def search(db: Session, q: str | None, role: Role | None, limit: int) -> list[AdminUserOut]:
    stmt = select(User)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        stmt = stmt.where(or_(User.email.ilike(pattern, escape="\\"), User.name.ilike(pattern, escape="\\")))
    if role is not None:
        stmt = stmt.where(User.role == role)
    users = list(db.execute(stmt.order_by(User.created_at.desc(), User.id).limit(limit)).scalars())
    return _out(db, users)


def change_role(db: Session, user_id: uuid.UUID, to: Role, admin: User) -> AdminUserOut:
    if to not in SWITCHABLE:
        raise Conflict("Only customer and rider accounts can be switched here")
    if user_id == admin.id:
        raise Conflict("You can't change your own account")

    with transaction(db):
        # Lock the account: two admins clicking at once make one change, not two.
        user = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
        if user is None:
            raise NotFound("Account not found")
        if user.role is to:
            return _out(db, [user])[0]  # already that: nothing to do, nothing to record
        if user.role not in SWITCHABLE:
            raise Conflict("Only customer and rider accounts can be switched here")

        if to is Role.RIDER:
            ordering = db.execute(
                select(exists().where(Order.customer_id == user.id, Order.status.in_(IN_PROGRESS)))
            ).scalar_one()
            if ordering:
                raise Conflict(f"{user.name} has an order in progress. Try again once it's delivered or cancelled")
        else:
            carrying = db.execute(
                select(
                    exists().where(
                        RiderAssignment.rider_id == user.id, RiderAssignment.status == AssignmentStatus.ACCEPTED
                    )
                    | exists().where(Order.rider_id == user.id, Order.status.in_(ACTIVE))
                )
            ).scalar_one()
            if carrying:
                raise Conflict(f"{user.name} is carrying a delivery. Try again once it's delivered")

        before = user.role
        user.role = to
        db.add(RoleChange(user_id=user.id, changed_by=admin.id, from_role=before, to_role=to))

    if to is Role.RIDER:
        with transaction(db):
            fresh = db.get(RiderProfile, user.id) is None
            profile = profile_for(db, user)  # offline, a bike, 2 orders, PENDING_VERIFICATION
            if fresh:
                # A new rider must be verified before riding (Rider Management): the
                # history says so. A former rider keeps the status they had.
                db.add(
                    RiderStatusChange(
                        user_id=user.id,
                        from_status=None,
                        to_status=profile.account_status,
                        reason="Made a rider by an admin; documents to be checked",
                        changed_by=admin.id,
                    )
                )
    else:
        # Off the road: lapses any open offer so no batch waits for them.
        # (Their rider profile stays, so switching back keeps vehicle and bag size.)
        set_status(db, user, RiderStatusIn(online=False))

    log_event(log, logging.INFO, "role changed", user_id=user.id, by=admin.id, from_role=before.value, to=to.value)
    return _out(db, [user])[0]


def history(db: Session, user_id: uuid.UUID) -> int:
    """How many times this account has been switched (for tests and support)."""
    return db.execute(select(func.count()).where(RoleChange.user_id == user_id)).scalar_one()
