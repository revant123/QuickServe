"""Store Manager Management (admins) and the store owner's own account.

Every route checks the role on the server. Admin routes: ADMIN only. A store
owner's routes only ever read their own account; store data goes through
ensure_can_manage (assignment + ACTIVE account) like every other partner API.
"""

import uuid

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.exceptions import NotFound, Unprocessable
from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user, require_roles
from app.modules.stores import performance, service
from app.modules.stores.model import OwnerAccountStatus
from app.modules.stores.schema import (
    AssignIn,
    MyOwnerProfile,
    OwnerConvertIn,
    OwnerCreated,
    OwnerCreateIn,
    OwnerDetail,
    OwnerPage,
    OwnerSort,
    OwnerStatusIn,
    OwnerSummary,
    PerformanceReport,
    ReassignIn,
    SetPrimaryIn,
    StorePage,
    StoreRow,
)
from app.modules.users.model import Role, User

router = APIRouter(tags=["admin: store owners"])
admin_only = require_roles(Role.ADMIN)
PERIODS = Query(30, ge=1, le=365, description="How many days back from now")


async def _read_picture(file: UploadFile) -> bytes:
    data = await file.read(service.AVATAR_MAX + 1)
    if not data:
        raise Unprocessable("The picture is empty")
    return data


# ---------- admin ----------


@router.get("/admin/store-owners", response_model=OwnerPage)
def owners(
    q: str | None = Query(default=None, max_length=100, description="Name, email, phone or owner ID (QSO-...)"),
    status: OwnerAccountStatus | None = None,
    sort: OwnerSort = OwnerSort.NAME,
    page: int = Query(1, ge=1, le=10_000),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Admins. Every store owner, with how many stores each manages."""
    return service.directory(db, q, status, sort, page, page_size)


@router.get("/admin/store-owners/summary", response_model=OwnerSummary)
def owners_summary(db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """Admins. Counts for the stat cards, including stores that need a manager."""
    return service.summary(db)


@router.post("/admin/store-owners", response_model=OwnerCreated, status_code=201)
def create_owner(body: OwnerCreateIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Admins. A new store-owner account. The response carries a one-time password,
    shown once: the owner must replace it at first login. An email that already
    has an account is refused (convert that account instead)."""
    return service.create_owner(db, body.name, body.email, body.phone, admin)


@router.post("/admin/store-owners/convert", response_model=OwnerDetail)
def convert(body: OwnerConvertIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Admins. An existing customer becomes a store owner: the same account, so
    their orders and history stay. Refused while they have an order in progress."""
    return service.convert_customer(db, body.user_id, body.phone, admin)


@router.get("/admin/store-owners/{user_id}", response_model=OwnerDetail)
def owner(user_id: uuid.UUID, db: Session = Depends(get_db), _: User = Depends(admin_only)):
    """Admins. Profile, assigned stores, status and assignment history."""
    return service.detail(db, user_id)


@router.post("/admin/store-owners/{user_id}/status", response_model=OwnerDetail)
def owner_status(
    user_id: uuid.UUID, body: OwnerStatusIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)
):
    """Admins. Activate, suspend or deactivate, with a reason. Takes effect on the
    owner's next request. Deactivating is refused while they're a store's primary manager."""
    return service.change_status(db, user_id, body.status, body.reason, admin)


@router.put("/admin/store-owners/{user_id}/avatar", status_code=204, response_class=Response)
async def owner_avatar(
    user_id: uuid.UUID, file: UploadFile = File(...), db: Session = Depends(get_db), _: User = Depends(admin_only)
):
    """Admins. Set the profile picture (PNG, JPEG or WebP, up to 256 KB)."""
    service.set_avatar(db, user_id, await _read_picture(file))
    return Response(status_code=204)


@router.delete("/admin/store-owners/{user_id}/avatar", status_code=204, response_class=Response)
def owner_avatar_remove(user_id: uuid.UUID, db: Session = Depends(get_db), _: User = Depends(admin_only)):
    service.set_avatar(db, user_id, None)
    return Response(status_code=204)


@router.post("/admin/store-owners/{user_id}/stores", response_model=OwnerDetail)
def assign(user_id: uuid.UUID, body: AssignIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Admins. Assign one or more stores. A store's first manager becomes its primary;
    `as_primary` makes this owner primary where someone else was."""
    return service.assign(db, user_id, body.store_ids, body.as_primary, admin)


@router.delete("/admin/store-owners/{user_id}/stores/{store_id}", response_model=OwnerDetail)
def unassign(
    user_id: uuid.UUID,
    store_id: uuid.UUID,
    new_primary_id: uuid.UUID | None = Query(default=None, description="Needed when removing the primary manager"),
    db: Session = Depends(get_db),
    admin: User = Depends(admin_only),
):
    """Admins. Remove a store from an owner. The primary can only be removed if
    another of the store's managers takes over."""
    return service.remove(db, user_id, store_id, admin, new_primary_id)


@router.get("/admin/store-owners/{user_id}/performance", response_model=PerformanceReport)
def owner_performance(
    user_id: uuid.UUID, days: int = PERIODS, db: Session = Depends(get_db), _: User = Depends(admin_only)
):
    """Admins. Owner-wise store performance: each assigned store, and the total."""
    return performance.for_owner(db, user_id, days)


@router.get("/admin/stores", response_model=StorePage)
def stores(
    q: str | None = Query(default=None, max_length=100),
    attention_only: bool = False,
    page: int = Query(1, ge=1, le=10_000),
    page_size: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Admins. Every store with its managers (primary first). `attention_only`:
    stores with no manager, or whose primary isn't active."""
    return service.store_page(db, q, attention_only, page, page_size)


@router.post("/admin/stores/{store_id}/primary", response_model=StoreRow)
def set_primary(
    store_id: uuid.UUID, body: SetPrimaryIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)
):
    """Admins. Make one of the store's managers its primary manager."""
    return service.set_primary(db, store_id, body.manager_id, admin)


@router.post("/admin/stores/{store_id}/reassign", response_model=StoreRow)
def reassign(store_id: uuid.UUID, body: ReassignIn, db: Session = Depends(get_db), admin: User = Depends(admin_only)):
    """Admins. Move a store from one owner to another; the new owner takes the old one's place."""
    return service.reassign(db, store_id, body.from_manager_id, body.to_manager_id, admin)


# ---------- the store owner's own account ----------


@router.get("/store-owner/me", response_model=MyOwnerProfile, tags=["partners"])
def me(db: Session = Depends(get_db), user: User = Depends(require_roles(Role.STORE_OWNER))):
    """Store owners. Your owner ID, account status and assigned stores (works while
    suspended, so the app can say why)."""
    return service.my_profile(db, user)


@router.put("/store-owner/me/avatar", status_code=204, response_class=Response, tags=["partners"])
async def my_avatar(
    file: UploadFile = File(...), db: Session = Depends(get_db), user: User = Depends(require_roles(Role.STORE_OWNER))
):
    service.set_avatar(db, user.id, await _read_picture(file))
    return Response(status_code=204)


@router.get("/store-owners/{user_id}/avatar", tags=["partners"])
def avatar(user_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The picture itself: admins, or the owner themselves."""
    if user.role is not Role.ADMIN and user.id != user_id:
        raise NotFound("No picture")
    data, kind = service.avatar(db, user_id)
    return Response(content=data, media_type=kind, headers={"Cache-Control": "private, no-store"})


@router.get("/restaurants/{restaurant_id}/performance", response_model=PerformanceReport, tags=["partners"])
def store_performance(
    restaurant_id: uuid.UUID,
    days: int = PERIODS,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.STORE_OWNER, Role.ADMIN)),
):
    """The store's managers (and admins). Orders, completion, sales, average order
    value, prep time and rating over the last `days` days."""
    return performance.for_store(db, restaurant_id, user, days)
