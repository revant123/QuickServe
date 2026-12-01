import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.modules.users.model import Role


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    # ADMIN and STORE_OWNER are deliberately not in this list: if anyone could
    # sign up as an admin or a store owner, the role would mean nothing. Admins
    # create store owners (or convert a customer) in Store Manager Management.
    role: Literal["CUSTOMER", "RIDER"] = "CUSTOMER"


class UserOut(BaseModel):
    # No password_hash here. The response schema decides what leaves the server.
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: EmailStr
    role: Role
    # True until someone whose account an admin created picks their own password.
    must_change_password: bool = False


class AdminUserOut(BaseModel):
    """An account as the admin People page shows it."""

    id: uuid.UUID
    name: str
    email: EmailStr
    role: Role
    created_at: datetime
    # Riders only: are they online right now? (null for everyone else)
    rider_online: bool | None


class RoleChangeIn(BaseModel):
    # Only these two can be switched by an admin; see users/admin.py for why.
    role: Literal["CUSTOMER", "RIDER"]
