"""Who may manage which store: the one place that answers it.

Every store-specific API (menu, stock, order board, sales, performance, offers,
open/closed) reaches this through restaurants.service.ensure_can_manage. The
rule, checked against the database on every request:

  - ADMIN: any store.
  - STORE_OWNER: only a store with a row in store_manager_assignments for them,
    and only while their account is ACTIVE.
  - anyone else: no store.

Checking the role without the assignment is Broken Object Level Authorization,
the top risk in the OWASP API Security Top 10: owner A changing owner B's menu
by editing an id in the URL.
"""

import uuid

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.exceptions import Forbidden
from app.modules.stores.model import OwnerAccountStatus, StoreManagerAssignment, StoreOwnerProfile
from app.modules.users.model import Role, User

NOT_ACTIVE = {
    OwnerAccountStatus.SUSPENDED: "Your store-owner account is suspended. Please contact QuickServe support.",
    OwnerAccountStatus.DEACTIVATED: "Your store-owner account is deactivated. Please contact QuickServe support.",
}


def owner_status(db: Session, user: User) -> OwnerAccountStatus | None:
    return db.execute(
        select(StoreOwnerProfile.account_status).where(StoreOwnerProfile.user_id == user.id)
    ).scalar_one_or_none()


def ensure_active_owner(db: Session, user: User) -> None:
    """For "my stores" style endpoints: a suspended or deactivated owner is told why."""
    if user.role is not Role.STORE_OWNER:
        raise Forbidden("This needs a store-owner account")
    status = owner_status(db, user)
    if status is None:
        raise Forbidden("Your store-owner profile isn't set up yet. Please contact QuickServe support.")
    if status is not OwnerAccountStatus.ACTIVE:
        raise Forbidden(NOT_ACTIVE[status])


def is_assigned(db: Session, store_id: uuid.UUID, user: User) -> bool:
    """An ACTIVE store owner with an assignment to this store. One indexed EXISTS."""
    if user.role is not Role.STORE_OWNER:
        return False
    return db.execute(
        select(
            exists()
            .where(
                StoreManagerAssignment.store_id == store_id,
                StoreManagerAssignment.manager_id == user.id,
            )
            .where(
                exists().where(
                    StoreOwnerProfile.user_id == user.id,
                    StoreOwnerProfile.account_status == OwnerAccountStatus.ACTIVE,
                )
            )
        )
    ).scalar_one()


def can_manage(db: Session, store_id: uuid.UUID, user: User) -> bool:
    return user.role is Role.ADMIN or is_assigned(db, store_id, user)


def store_ids(db: Session, user: User) -> list[uuid.UUID]:
    return list(
        db.execute(
            select(StoreManagerAssignment.store_id).where(StoreManagerAssignment.manager_id == user.id)
        ).scalars()
    )


def manager_ids(db: Session, store_id: uuid.UUID) -> list[uuid.UUID]:
    """The ACTIVE managers of a store, primary first: who gets its notifications."""
    return list(
        db.execute(
            select(StoreManagerAssignment.manager_id)
            .join(StoreOwnerProfile, StoreOwnerProfile.user_id == StoreManagerAssignment.manager_id)
            .where(
                StoreManagerAssignment.store_id == store_id,
                StoreOwnerProfile.account_status == OwnerAccountStatus.ACTIVE,
            )
            .order_by(StoreManagerAssignment.is_primary.desc(), StoreManagerAssignment.assigned_at)
        ).scalars()
    )
