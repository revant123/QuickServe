import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, Timestamps, UUIDPrimaryKey


class Role(str, enum.Enum):
    CUSTOMER = "CUSTOMER"
    # Owns or manages one or more stores (restaurants). "Store owner" and "store
    # manager" are the same role; which stores is store_manager_assignments.
    STORE_OWNER = "STORE_OWNER"
    RIDER = "RIDER"  # delivery partner
    ADMIN = "ADMIN"  # support / operations staff


class User(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "users"

    name: Mapped[str] = mapped_column(String(100))
    # unique=True creates a unique index, which also makes login lookups by email fast.
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role, name="user_role"), default=Role.CUSTOMER)
    # Optional, unique, stored normalized as +<country><number> (e.g. +919876543210).
    # Required for riders (support and customers need to reach them).
    phone: Mapped[str | None] = mapped_column(String(16), unique=True)
    # Set when an admin created the account with a one-time password: until the
    # person picks their own, the API allows only "who am I" and "change password".
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class RoleChange(UUIDPrimaryKey, Base):
    """Append-only record of an admin switching someone's account type: who,
    from what, to what, and which admin did it. Rows are never updated."""

    __tablename__ = "role_changes"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    changed_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    from_role: Mapped[Role] = mapped_column(Enum(Role, name="user_role", create_type=False))
    to_role: Mapped[Role] = mapped_column(Enum(Role, name="user_role", create_type=False))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
