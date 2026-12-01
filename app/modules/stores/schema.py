"""Shapes for Store Manager Management (admin) and the store owner's own profile."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.modules.stores.model import AssignmentAction, OwnerAccountStatus


def _strip(v):
    return v.strip() if isinstance(v, str) else v


class OwnerCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    phone: str = Field(min_length=8, max_length=20)

    _clean = field_validator("name", "phone", mode="before")(_strip)


class OwnerConvertIn(BaseModel):
    user_id: uuid.UUID
    phone: str | None = Field(default=None, min_length=8, max_length=20, description="Needed if the account has none")


class OwnerStatusIn(BaseModel):
    status: OwnerAccountStatus
    reason: str = Field(min_length=5, max_length=500)

    _clean = field_validator("reason", mode="before")(_strip)


class AssignIn(BaseModel):
    store_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    as_primary: bool = False  # make this owner the primary manager of these stores


class SetPrimaryIn(BaseModel):
    manager_id: uuid.UUID


class ReassignIn(BaseModel):
    from_manager_id: uuid.UUID
    to_manager_id: uuid.UUID


class OwnerSort(str, Enum):
    NAME = "name"
    NEWEST = "newest"
    STORES = "stores"


class OwnerRow(BaseModel):
    user_id: uuid.UUID
    owner_code: str
    name: str
    email: str
    phone: str | None
    account_status: OwnerAccountStatus
    stores: int
    primary_stores: int
    created_at: datetime
    has_avatar: bool


class OwnerPage(BaseModel):
    items: list[OwnerRow]
    total: int
    page: int
    page_size: int


class OwnerSummary(BaseModel):
    owners: int
    active: int
    suspended: int
    deactivated: int
    stores: int
    unassigned_stores: int  # no manager at all
    stores_without_active_primary: int  # the primary is suspended (or none): orders may go unanswered


class AssignedStore(BaseModel):
    store_id: uuid.UUID
    name: str
    address: str
    is_open: bool
    is_primary: bool
    assigned_at: datetime
    other_managers: int


class StatusEvent(BaseModel):
    from_status: OwnerAccountStatus | None
    to_status: OwnerAccountStatus
    reason: str
    by: str  # an admin's name, or "System"
    created_at: datetime


class AssignmentEvent(BaseModel):
    store_id: uuid.UUID
    store_name: str
    manager_id: uuid.UUID
    manager_name: str
    action: AssignmentAction
    note: str
    by: str
    created_at: datetime


class OwnerDetail(BaseModel):
    user_id: uuid.UUID
    owner_code: str
    name: str
    email: str
    phone: str | None
    account_status: OwnerAccountStatus
    created_at: datetime  # when the account was created
    owner_since: datetime  # when it became a store-owner account
    has_avatar: bool
    must_change_password: bool
    stores: list[AssignedStore]
    status_history: list[StatusEvent]
    assignment_history: list[AssignmentEvent]


class OwnerCreated(BaseModel):
    owner: OwnerDetail
    # Shown once to the admin, never stored or logged in plain text. The owner
    # must replace it at first login.
    temporary_password: str


class StoreManager(BaseModel):
    user_id: uuid.UUID
    name: str
    owner_code: str
    is_primary: bool
    account_status: OwnerAccountStatus


class StoreRow(BaseModel):
    store_id: uuid.UUID
    name: str
    address: str
    is_open: bool
    managers: list[StoreManager]  # primary first
    needs_attention: bool  # no manager, or no ACTIVE primary


class StorePage(BaseModel):
    items: list[StoreRow]
    total: int
    page: int
    page_size: int


class StorePerformance(BaseModel):
    store_id: uuid.UUID
    name: str
    is_primary: bool | None = None  # set when listed for one owner
    orders: int  # paid orders placed in the period
    delivered: int
    cancelled_or_rejected: int
    missed: int  # rejected automatically: nobody accepted in time
    food_sales: Decimal  # delivered orders: items + packaging
    avg_order_value: Decimal | None
    avg_prep_minutes: float | None
    completion_rate: float | None  # delivered / finished orders
    rating: Decimal | None  # all-time, shown once there are enough ratings
    rating_count: int


class PerformanceReport(BaseModel):
    days: int
    since: datetime
    until: datetime
    stores: list[StorePerformance]
    totals: StorePerformance | None  # across the stores, for an owner


class MyOwnerProfile(BaseModel):
    """What a store owner sees about their own account."""

    user_id: uuid.UUID
    owner_code: str
    name: str
    email: str
    phone: str | None
    account_status: OwnerAccountStatus
    created_at: datetime
    has_avatar: bool
    stores: list[AssignedStore]
