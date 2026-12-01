"""Store owners and which stores (restaurants) they manage.

There is exactly one management role below ADMIN: STORE_OWNER. "Store owner"
and "store manager" are the same person and the same role; the people who own
or run a restaurant. Which restaurants each of them may manage is the
store_manager_assignments table, and nothing else: every store-specific API
checks it (restaurants/service.ensure_can_manage).

Ownership policy:
  - A store that has managers has exactly one PRIMARY manager (the database
    allows at most one; the service never leaves a managed store without one).
  - Additional managers are optional and have the same powers over that store.
  - Only ACTIVE store owners can be assigned, and only they can use the
    partner app. Suspending or deactivating revokes access at once; history
    (orders, assignments, status changes) is never deleted.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.database.base import Base, Timestamps, UUIDPrimaryKey


class OwnerAccountStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"  # temporary: no access, assignments kept
    DEACTIVATED = "DEACTIVATED"  # long-term: no access, additional assignments removed


class AssignmentAction(str, enum.Enum):
    ASSIGNED = "ASSIGNED"
    REMOVED = "REMOVED"
    PRIMARY_SET = "PRIMARY_SET"
    PRIMARY_UNSET = "PRIMARY_UNSET"


class StoreOwnerProfile(Timestamps, Base):
    """The store-owner side of a user account (the account itself stays in users:
    name, email, phone, created_at). One row per STORE_OWNER, ever: kept when the
    account is deactivated."""

    __tablename__ = "store_owner_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    # QSO-1001, QSO-1002, ...: what admins and support say out loud.
    owner_code: Mapped[str] = mapped_column(
        String(12), unique=True, server_default=text("'QSO-' || nextval('store_owner_code_seq')")
    )
    account_status: Mapped[OwnerAccountStatus] = mapped_column(
        Enum(OwnerAccountStatus, name="store_owner_account_status"), default=OwnerAccountStatus.ACTIVE
    )
    # A small profile picture (<= 256 KB, PNG/JPEG/WebP checked by its bytes).
    # deferred: never loaded unless asked for, so directory queries stay small.
    avatar: Mapped[bytes | None] = deferred(mapped_column(LargeBinary))
    avatar_type: Mapped[str | None] = mapped_column(String(20))
    avatar_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(avatar IS NULL) = (avatar_type IS NULL)", name="avatar_has_type"),
        CheckConstraint("avatar IS NULL OR octet_length(avatar) <= 262144", name="avatar_max_256kb"),
    )


class StoreManagerAssignment(UUIDPrimaryKey, Base):
    """Store owner X may manage store Y. Deleting a row revokes access (the
    event log keeps the history)."""

    __tablename__ = "store_manager_assignments"

    manager_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    store_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id", ondelete="RESTRICT"))
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    assigned_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))  # null: the migration

    __table_args__ = (
        # One row per (manager, store); it also serves "the stores of manager X".
        UniqueConstraint("manager_id", "store_id", name="uq_store_manager_assignments_manager_store"),
        # "The managers of store Y" (every store-specific request checks this).
        Index("ix_store_manager_assignments_store_id", "store_id"),
        # At most one primary manager per store, enforced by the database.
        Index(
            "uq_store_manager_assignments_one_primary",
            "store_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
    )


class StoreAssignmentEvent(UUIDPrimaryKey, Base):
    """Append-only history of assignments: never updated or deleted."""

    __tablename__ = "store_assignment_events"

    store_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"))
    manager_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[AssignmentAction] = mapped_column(Enum(AssignmentAction, name="store_assignment_action"))
    note: Mapped[str] = mapped_column(String(300), default="", server_default=text("''"))
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))  # null: the migration
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_store_assignment_events_store_time", "store_id", "created_at"),
        Index("ix_store_assignment_events_manager_time", "manager_id", "created_at"),
    )


class OwnerStatusChange(UUIDPrimaryKey, Base):
    """Append-only history of a store owner's account status, with the reason."""

    __tablename__ = "store_owner_status_changes"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    from_status: Mapped[OwnerAccountStatus | None] = mapped_column(
        Enum(OwnerAccountStatus, name="store_owner_account_status", create_type=False)
    )
    to_status: Mapped[OwnerAccountStatus] = mapped_column(
        Enum(OwnerAccountStatus, name="store_owner_account_status", create_type=False)
    )
    reason: Mapped[str] = mapped_column(String(500))
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
