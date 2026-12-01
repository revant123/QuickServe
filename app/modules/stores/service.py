"""Store Manager Management: store-owner accounts and store assignments.

Accounts
  - create: a new STORE_OWNER account with a one-time password the admin hands
    over; the owner must choose their own at first login (must_change_password).
    An email that already has an account is refused: convert that account instead.
  - convert: an existing CUSTOMER becomes a STORE_OWNER. Same account, same id:
    their past orders, reviews and addresses stay theirs. Refused while they have
    an order in progress (owners can't use the customer app to follow it).
  - status: ACTIVE <-> SUSPENDED, either -> DEACTIVATED, DEACTIVATED -> ACTIVE,
    always with a reason, recorded in store_owner_status_changes. Access is
    checked against the database on every request, so a change applies at once.
    Deactivating is refused while the person is a store's primary manager (the
    store would have nobody answering its orders); their additional
    assignments are removed, with history. Suspending keeps assignments.

Assignment policy (store_manager_assignments)
  - A managed store has exactly one primary manager; others are additional.
  - Only ACTIVE store owners can be given stores.
  - Removing the primary needs a new primary from the store's other managers;
    removing a store's only manager is refused (reassign it instead).
  - Every change is an append-only store_assignment_events row.

Locking: every change locks the affected store rows (in id order, so two admins
can't deadlock) and the owner's profile, so concurrent clicks can't leave a
store with two primaries or none.
"""

import logging
import secrets
import uuid

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import Conflict, NotFound, Unprocessable
from app.core.logging import log_event
from app.core.security import hash_password
from app.database.session import transaction
from app.modules.delivery.rider_accounts import normalize_phone
from app.modules.orders.dispatch import ACTIVE
from app.modules.orders.model import Order, OrderStatus
from app.modules.restaurants.model import Restaurant
from app.modules.stores.model import (
    AssignmentAction,
    OwnerAccountStatus,
    OwnerStatusChange,
    StoreAssignmentEvent,
    StoreManagerAssignment,
    StoreOwnerProfile,
)
from app.modules.stores.schema import (
    AssignedStore,
    AssignmentEvent,
    MyOwnerProfile,
    OwnerCreated,
    OwnerDetail,
    OwnerPage,
    OwnerRow,
    OwnerSort,
    OwnerSummary,
    StatusEvent,
    StoreManager,
    StorePage,
    StoreRow,
)
from app.modules.users.model import Role, RoleChange, User

log = logging.getLogger("quickserve.stores")

S = OwnerAccountStatus
TRANSITIONS: dict[S, tuple[S, ...]] = {
    S.ACTIVE: (S.SUSPENDED, S.DEACTIVATED),
    S.SUSPENDED: (S.ACTIVE, S.DEACTIVATED),
    S.DEACTIVATED: (S.ACTIVE,),
}
IN_PROGRESS = (OrderStatus.PLACED, OrderStatus.PAID, *ACTIVE)
AVATAR_TYPES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}
AVATAR_MAX = 256 * 1024


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------- reading ----------


def _owner(db: Session, user_id: uuid.UUID, lock: bool = False) -> tuple[User, StoreOwnerProfile]:
    q = select(User, StoreOwnerProfile).join(StoreOwnerProfile, StoreOwnerProfile.user_id == User.id)
    q = q.where(User.id == user_id)
    if lock:
        q = q.with_for_update(of=StoreOwnerProfile)
    row = db.execute(q).first()
    if row is None:
        raise NotFound("Store owner not found")
    return row[0], row[1]


def _stores_of(db: Session, user_id: uuid.UUID) -> list[AssignedStore]:
    others = (
        select(func.count())
        .select_from(StoreManagerAssignment)
        .where(
            StoreManagerAssignment.store_id == Restaurant.id,
            StoreManagerAssignment.manager_id != user_id,
        )
        .correlate(Restaurant)
        .scalar_subquery()
    )
    rows = db.execute(
        select(StoreManagerAssignment, Restaurant, others)
        .join(Restaurant, Restaurant.id == StoreManagerAssignment.store_id)
        .where(StoreManagerAssignment.manager_id == user_id)
        .order_by(StoreManagerAssignment.is_primary.desc(), Restaurant.name)
    ).all()
    return [
        AssignedStore(
            store_id=r.id,
            name=r.name,
            address=r.address,
            is_open=r.is_open,
            is_primary=a.is_primary,
            assigned_at=a.assigned_at,
            other_managers=n,
        )
        for a, r, n in rows
    ]


def detail(db: Session, user_id: uuid.UUID) -> OwnerDetail:
    with transaction(db):
        user, profile = _owner(db, user_id)
        admins = aliased(User)
        status_history = [
            StatusEvent(
                from_status=c.from_status,
                to_status=c.to_status,
                reason=c.reason,
                by=by or "System",
                created_at=c.created_at,
            )
            for c, by in db.execute(
                select(OwnerStatusChange, admins.name)
                .outerjoin(admins, admins.id == OwnerStatusChange.admin_id)
                .where(OwnerStatusChange.owner_id == user_id)
                .order_by(OwnerStatusChange.created_at.desc(), OwnerStatusChange.id)
                .limit(50)
            ).all()
        ]
        managers = aliased(User)
        assignment_history = [
            AssignmentEvent(
                store_id=e.store_id,
                store_name=store,
                manager_id=e.manager_id,
                manager_name=manager,
                action=e.action,
                note=e.note,
                by=by or "System",
                created_at=e.created_at,
            )
            for e, store, manager, by in db.execute(
                select(StoreAssignmentEvent, Restaurant.name, managers.name, admins.name)
                .join(Restaurant, Restaurant.id == StoreAssignmentEvent.store_id)
                .join(managers, managers.id == StoreAssignmentEvent.manager_id)
                .outerjoin(admins, admins.id == StoreAssignmentEvent.admin_id)
                .where(StoreAssignmentEvent.manager_id == user_id)
                .order_by(StoreAssignmentEvent.created_at.desc(), StoreAssignmentEvent.id)
                .limit(50)
            ).all()
        ]
        return OwnerDetail(
            user_id=user.id,
            owner_code=profile.owner_code,
            name=user.name,
            email=user.email,
            phone=user.phone,
            account_status=profile.account_status,
            created_at=user.created_at,
            owner_since=profile.created_at,
            has_avatar=profile.avatar_type is not None,
            must_change_password=user.must_change_password,
            stores=_stores_of(db, user_id),
            status_history=status_history,
            assignment_history=assignment_history,
        )


def my_profile(db: Session, user: User) -> MyOwnerProfile:
    """A store owner's own account: no audit trail, no other owners' names."""
    with transaction(db):
        _, profile = _owner(db, user.id)
        return MyOwnerProfile(
            user_id=user.id,
            owner_code=profile.owner_code,
            name=user.name,
            email=user.email,
            phone=user.phone,
            account_status=profile.account_status,
            created_at=user.created_at,
            has_avatar=profile.avatar_type is not None,
            stores=_stores_of(db, user.id),
        )


def directory(
    db: Session,
    q: str | None = None,
    status: OwnerAccountStatus | None = None,
    sort: OwnerSort = OwnerSort.NAME,
    page: int = 1,
    page_size: int = 20,
) -> OwnerPage:
    counts = (
        select(
            StoreManagerAssignment.manager_id.label("manager_id"),
            func.count().label("stores"),
            func.count().filter(StoreManagerAssignment.is_primary).label("primary_stores"),
        )
        .group_by(StoreManagerAssignment.manager_id)
        .subquery()
    )
    stores = func.coalesce(counts.c.stores, 0)
    primary = func.coalesce(counts.c.primary_stores, 0)
    base = (
        select(User, StoreOwnerProfile, stores, primary)
        .join(StoreOwnerProfile, StoreOwnerProfile.user_id == User.id)
        .outerjoin(counts, counts.c.manager_id == User.id)
    )
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        base = base.where(
            or_(
                User.name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
                User.phone.ilike(pattern, escape="\\"),
                StoreOwnerProfile.owner_code.ilike(pattern, escape="\\"),
            )
        )
    if status is not None:
        base = base.where(StoreOwnerProfile.account_status == status)
    order = {
        OwnerSort.NAME: (User.name, User.id),
        OwnerSort.NEWEST: (StoreOwnerProfile.created_at.desc(), User.id),
        OwnerSort.STORES: (stores.desc(), User.name, User.id),
    }[sort]
    with transaction(db):
        total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
        rows = db.execute(base.order_by(*order).limit(page_size).offset((page - 1) * page_size)).all()
    return OwnerPage(
        items=[
            OwnerRow(
                user_id=u.id,
                owner_code=p.owner_code,
                name=u.name,
                email=u.email,
                phone=u.phone,
                account_status=p.account_status,
                stores=n,
                primary_stores=k,
                created_at=u.created_at,
                has_avatar=p.avatar_type is not None,
            )
            for u, p, n, k in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


def _active_primary():
    return exists().where(
        StoreManagerAssignment.store_id == Restaurant.id,
        StoreManagerAssignment.is_primary,
        StoreOwnerProfile.user_id == StoreManagerAssignment.manager_id,
        StoreOwnerProfile.account_status == OwnerAccountStatus.ACTIVE,
    )


def summary(db: Session) -> OwnerSummary:
    with transaction(db):
        by_status = dict(
            db.execute(
                select(StoreOwnerProfile.account_status, func.count()).group_by(StoreOwnerProfile.account_status)
            ).all()
        )
        stores, unassigned, no_primary = db.execute(
            select(
                func.count(),
                func.count().filter(~exists().where(StoreManagerAssignment.store_id == Restaurant.id)),
                func.count().filter(~_active_primary()),
            ).select_from(Restaurant)
        ).one()
    return OwnerSummary(
        owners=sum(by_status.values()),
        active=by_status.get(S.ACTIVE, 0),
        suspended=by_status.get(S.SUSPENDED, 0),
        deactivated=by_status.get(S.DEACTIVATED, 0),
        stores=stores,
        unassigned_stores=unassigned,
        stores_without_active_primary=no_primary,
    )


def store_page(
    db: Session, q: str | None = None, attention_only: bool = False, page: int = 1, page_size: int = 50
) -> StorePage:
    """Every store with its managers: what the assignment screen picks from."""
    base = select(Restaurant)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        base = base.where(
            or_(Restaurant.name.ilike(pattern, escape="\\"), Restaurant.address.ilike(pattern, escape="\\"))
        )
    if attention_only:
        base = base.where(~_active_primary())
    with transaction(db):
        total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
        stores = list(
            db.execute(
                base.order_by(Restaurant.name, Restaurant.id).limit(page_size).offset((page - 1) * page_size)
            ).scalars()
        )
        managers: dict[uuid.UUID, list[StoreManager]] = {s.id: [] for s in stores}
        for a, u, p in db.execute(
            select(StoreManagerAssignment, User, StoreOwnerProfile)
            .join(User, User.id == StoreManagerAssignment.manager_id)
            .join(StoreOwnerProfile, StoreOwnerProfile.user_id == User.id)
            .where(StoreManagerAssignment.store_id.in_(list(managers)))
            .order_by(StoreManagerAssignment.is_primary.desc(), User.name)
        ).all():
            managers[a.store_id].append(
                StoreManager(
                    user_id=u.id,
                    name=u.name,
                    owner_code=p.owner_code,
                    is_primary=a.is_primary,
                    account_status=p.account_status,
                )
            )
    return StorePage(
        items=[
            StoreRow(
                store_id=s.id,
                name=s.name,
                address=s.address,
                is_open=s.is_open,
                managers=managers[s.id],
                needs_attention=not any(m.is_primary and m.account_status is S.ACTIVE for m in managers[s.id]),
            )
            for s in stores
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


# ---------- accounts ----------


def _record_status(db: Session, user_id: uuid.UUID, frm: S | None, to: S, reason: str, admin: User | None) -> None:
    db.add(
        OwnerStatusChange(
            owner_id=user_id, from_status=frm, to_status=to, reason=reason, admin_id=admin.id if admin else None
        )
    )


def create_owner(db: Session, name: str, email: str, phone: str, admin: User) -> OwnerCreated:
    email = email.strip().lower()
    phone = normalize_phone(phone)
    temporary = secrets.token_urlsafe(12)  # 16 characters, ~96 bits
    try:
        with transaction(db):
            if db.execute(select(exists().where(User.email == email))).scalar_one():
                raise Conflict("An account with this email already exists. If it's a customer, convert it instead")
            if db.execute(select(exists().where(User.phone == phone))).scalar_one():
                raise Conflict("Another account already uses this phone number")
            user = User(
                name=name,
                email=email,
                phone=phone,
                role=Role.STORE_OWNER,
                password_hash=hash_password(temporary),
                must_change_password=True,
            )
            db.add(user)
            db.flush()
            db.add(StoreOwnerProfile(user_id=user.id, account_status=S.ACTIVE))
            _record_status(db, user.id, None, S.ACTIVE, "Account created by an admin", admin)
    except IntegrityError:
        raise Conflict("An account with this email or phone number already exists") from None
    log_event(log, logging.INFO, "store owner created", user_id=user.id, by=admin.id)  # never the password
    return OwnerCreated(owner=detail(db, user.id), temporary_password=temporary)


def convert_customer(db: Session, user_id: uuid.UUID, phone: str | None, admin: User) -> OwnerDetail:
    """The same account becomes a store owner: no second account, history kept."""
    phone = normalize_phone(phone) if phone else None
    try:
        with transaction(db):
            user = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
            if user is None:
                raise NotFound("Account not found")
            if user.role is not Role.CUSTOMER:
                raise Conflict(f"Only customer accounts can be converted ({user.name} is {user.role.value.lower()})")
            ordering = db.execute(
                select(exists().where(Order.customer_id == user.id, Order.status.in_(IN_PROGRESS)))
            ).scalar_one()
            if ordering:
                raise Conflict(f"{user.name} has an order in progress. Try again once it's delivered or cancelled")
            if phone and user.phone != phone:
                if db.execute(select(exists().where(User.phone == phone, User.id != user.id))).scalar_one():
                    raise Conflict("Another account already uses this phone number")
                user.phone = phone
            if user.phone is None:
                raise Unprocessable("Add a phone number: store owners need one so support can reach them")
            user.role = Role.STORE_OWNER
            db.add(RoleChange(user_id=user.id, changed_by=admin.id, from_role=Role.CUSTOMER, to_role=Role.STORE_OWNER))
            profile = db.get(StoreOwnerProfile, user.id)
            if profile is None:
                db.add(StoreOwnerProfile(user_id=user.id, account_status=S.ACTIVE))
                _record_status(db, user.id, None, S.ACTIVE, "Customer account converted to a store owner", admin)
            elif profile.account_status is not S.ACTIVE:
                _record_status(db, user.id, profile.account_status, S.ACTIVE, "Converted back to a store owner", admin)
                profile.account_status = S.ACTIVE
    except IntegrityError:
        raise Conflict("Another account already uses this phone number") from None
    log_event(log, logging.INFO, "customer converted to store owner", user_id=user_id, by=admin.id)
    return detail(db, user_id)


def change_status(db: Session, user_id: uuid.UUID, to: S, reason: str, admin: User) -> OwnerDetail:
    with transaction(db):
        user, profile = _owner(db, user_id, lock=True)
        if to is profile.account_status:
            return detail(db, user_id)
        if to not in TRANSITIONS[profile.account_status]:
            raise Conflict(f"A {profile.account_status.value.lower()} account can't be made {to.value.lower()}")
        if to is S.DEACTIVATED:
            primary_of = list(
                db.execute(
                    select(Restaurant.name)
                    .join(StoreManagerAssignment, StoreManagerAssignment.store_id == Restaurant.id)
                    .where(StoreManagerAssignment.manager_id == user_id, StoreManagerAssignment.is_primary)
                    .order_by(Restaurant.name)
                ).scalars()
            )
            if primary_of:
                raise Conflict(
                    f"{user.name} is the primary manager of {', '.join(primary_of)}. "
                    "Reassign those stores or choose another primary first"
                )
            for a in db.execute(
                select(StoreManagerAssignment).where(StoreManagerAssignment.manager_id == user_id)
            ).scalars():
                _event(db, a.store_id, user_id, AssignmentAction.REMOVED, "Account deactivated", admin)
                db.delete(a)
        _record_status(db, user_id, profile.account_status, to, reason, admin)
        profile.account_status = to
    log_event(log, logging.INFO, "store owner status changed", user_id=user_id, by=admin.id, to=to.value)
    return detail(db, user_id)


def set_avatar(db: Session, user_id: uuid.UUID, data: bytes | None) -> None:
    """None removes it. The type comes from the file's own bytes, never its name
    or the browser's claim, so a script can't be uploaded as a 'picture'."""
    kind = None
    if data is not None:
        if len(data) > AVATAR_MAX:
            raise Unprocessable("The picture must be 256 KB or smaller")
        kind = next((t for magic, t in AVATAR_TYPES.items() if data.startswith(magic)), None)
        if kind is None and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = "image/webp"
        if kind is None:
            raise Unprocessable("Upload a PNG, JPEG or WebP picture")
    with transaction(db):
        _, profile = _owner(db, user_id, lock=True)
        profile.avatar, profile.avatar_type = data, kind
        profile.avatar_updated_at = func.now() if data is not None else None


def avatar(db: Session, user_id: uuid.UUID) -> tuple[bytes, str]:
    with transaction(db):
        row = db.execute(
            select(StoreOwnerProfile.avatar, StoreOwnerProfile.avatar_type).where(StoreOwnerProfile.user_id == user_id)
        ).first()
    if row is None or row[0] is None:
        raise NotFound("No picture")
    return row[0], row[1]


# ---------- assignments ----------


def _event(db: Session, store_id, manager_id, action: AssignmentAction, note: str, admin: User | None) -> None:
    db.add(
        StoreAssignmentEvent(
            store_id=store_id,
            manager_id=manager_id,
            action=action,
            note=note[:300],
            admin_id=admin.id if admin else None,
        )
    )


def _lock_stores(db: Session, store_ids: list[uuid.UUID]) -> dict[uuid.UUID, Restaurant]:
    ids = sorted(set(store_ids))
    found = {
        r.id: r
        for r in db.execute(
            select(Restaurant).where(Restaurant.id.in_(ids)).order_by(Restaurant.id).with_for_update()
        ).scalars()
    }
    missing = [i for i in ids if i not in found]
    if missing:
        raise NotFound(f"Store not found: {missing[0]}")
    return found


def _assignments(db: Session, store_id: uuid.UUID) -> list[StoreManagerAssignment]:
    return list(db.execute(select(StoreManagerAssignment).where(StoreManagerAssignment.store_id == store_id)).scalars())


def _make_primary(db: Session, store: Restaurant, target: StoreManagerAssignment, admin: User, note: str) -> None:
    for a in _assignments(db, store.id):
        if a.is_primary and a.id != target.id:
            a.is_primary = False
            _event(db, store.id, a.manager_id, AssignmentAction.PRIMARY_UNSET, note, admin)
    db.flush()  # the old primary is cleared before the new one: the unique index never sees two
    if not target.is_primary:
        target.is_primary = True
        _event(db, store.id, target.manager_id, AssignmentAction.PRIMARY_SET, note, admin)


def _require_active(user: User, profile: StoreOwnerProfile) -> None:
    if profile.account_status is not S.ACTIVE:
        raise Conflict(
            f"{user.name}'s account is {profile.account_status.value.lower()}: only active store owners get stores"
        )


def assign(db: Session, owner_id: uuid.UUID, store_ids: list[uuid.UUID], as_primary: bool, admin: User) -> OwnerDetail:
    with transaction(db):
        stores = _lock_stores(db, store_ids)
        user, profile = _owner(db, owner_id, lock=True)
        _require_active(user, profile)
        for store in sorted(stores.values(), key=lambda s: s.name):
            current = _assignments(db, store.id)
            mine = next((a for a in current if a.manager_id == owner_id), None)
            if mine is None:
                mine = StoreManagerAssignment(
                    manager_id=owner_id, store_id=store.id, is_primary=False, assigned_by=admin.id
                )
                db.add(mine)
                db.flush()
                _event(db, store.id, owner_id, AssignmentAction.ASSIGNED, f"Assigned to {user.name}", admin)
            # The first manager of a store is its primary; otherwise only if asked.
            if as_primary or not any(a.is_primary for a in current):
                _make_primary(db, store, mine, admin, f"{user.name} is now the primary manager")
    log_event(log, logging.INFO, "stores assigned", owner_id=owner_id, stores=len(stores), by=admin.id)
    return detail(db, owner_id)


def remove(
    db: Session, owner_id: uuid.UUID, store_id: uuid.UUID, admin: User, new_primary_id: uuid.UUID | None = None
) -> OwnerDetail:
    with transaction(db):
        store = _lock_stores(db, [store_id])[store_id]
        user, _ = _owner(db, owner_id, lock=True)
        current = _assignments(db, store_id)
        mine = next((a for a in current if a.manager_id == owner_id), None)
        if mine is None:
            raise NotFound(f"{store.name} isn't assigned to {user.name}")
        others = [a for a in current if a.manager_id != owner_id]
        if mine.is_primary:
            if not others:
                raise Conflict(
                    f"{user.name} is the only manager of {store.name}. Reassign the store to someone else instead"
                )
            successor = next((a for a in others if a.manager_id == new_primary_id), None)
            if successor is None:
                raise Conflict(f"{user.name} is the primary manager of {store.name}: choose who becomes primary")
            successor_user, successor_profile = _owner(db, successor.manager_id)
            _require_active(successor_user, successor_profile)
            mine.is_primary = False
            _event(db, store_id, owner_id, AssignmentAction.PRIMARY_UNSET, "Removed from the store", admin)
            db.flush()
            successor.is_primary = True
            _event(
                db, store_id, successor.manager_id, AssignmentAction.PRIMARY_SET, f"Took over from {user.name}", admin
            )
        db.delete(mine)
        _event(db, store_id, owner_id, AssignmentAction.REMOVED, f"Removed from {store.name}", admin)
    log_event(log, logging.INFO, "store unassigned", owner_id=owner_id, store_id=store_id, by=admin.id)
    return detail(db, owner_id)


def set_primary(db: Session, store_id: uuid.UUID, manager_id: uuid.UUID, admin: User) -> StoreRow:
    with transaction(db):
        store = _lock_stores(db, [store_id])[store_id]
        user, profile = _owner(db, manager_id, lock=True)
        _require_active(user, profile)
        target = next((a for a in _assignments(db, store_id) if a.manager_id == manager_id), None)
        if target is None:
            raise Conflict(f"Assign {store.name} to {user.name} first")
        _make_primary(db, store, target, admin, f"{user.name} is now the primary manager")
    return _store_row(db, store_id)


def reassign(db: Session, store_id: uuid.UUID, from_id: uuid.UUID, to_id: uuid.UUID, admin: User) -> StoreRow:
    """Move a store from one manager to another in one step. The new manager takes
    over the old one's place (primary or additional)."""
    if from_id == to_id:
        raise Conflict("Choose a different store owner")
    with transaction(db):
        store = _lock_stores(db, [store_id])[store_id]
        for uid in sorted((from_id, to_id)):  # lock both profiles in a fixed order
            _owner(db, uid, lock=True)
        old_user, _ = _owner(db, from_id)
        new_user, new_profile = _owner(db, to_id)
        _require_active(new_user, new_profile)
        current = _assignments(db, store_id)
        old = next((a for a in current if a.manager_id == from_id), None)
        if old is None:
            raise NotFound(f"{store.name} isn't assigned to {old_user.name}")
        new = next((a for a in current if a.manager_id == to_id), None)
        note = f"Reassigned from {old_user.name} to {new_user.name}"
        was_primary = old.is_primary
        if was_primary:
            old.is_primary = False
            _event(db, store_id, from_id, AssignmentAction.PRIMARY_UNSET, note, admin)
            db.flush()
        if new is None:
            new = StoreManagerAssignment(manager_id=to_id, store_id=store_id, is_primary=False, assigned_by=admin.id)
            db.add(new)
            _event(db, store_id, to_id, AssignmentAction.ASSIGNED, note, admin)
        db.delete(old)
        _event(db, store_id, from_id, AssignmentAction.REMOVED, note, admin)
        db.flush()
        if was_primary:
            new.is_primary = True
            _event(db, store_id, to_id, AssignmentAction.PRIMARY_SET, note, admin)
    log_event(log, logging.INFO, "store reassigned", store_id=store_id, by=admin.id)
    return _store_row(db, store_id)


def _store_row(db: Session, store_id: uuid.UUID) -> StoreRow:
    with transaction(db):
        store = db.get(Restaurant, store_id)
        managers = [
            StoreManager(
                user_id=u.id,
                name=u.name,
                owner_code=p.owner_code,
                is_primary=a.is_primary,
                account_status=p.account_status,
            )
            for a, u, p in db.execute(
                select(StoreManagerAssignment, User, StoreOwnerProfile)
                .join(User, User.id == StoreManagerAssignment.manager_id)
                .join(StoreOwnerProfile, StoreOwnerProfile.user_id == User.id)
                .where(StoreManagerAssignment.store_id == store_id)
                .order_by(StoreManagerAssignment.is_primary.desc(), User.name)
            ).all()
        ]
    return StoreRow(
        store_id=store.id,
        name=store.name,
        address=store.address,
        is_open=store.is_open,
        managers=managers,
        needs_attention=not any(m.is_primary and m.account_status is S.ACTIVE for m in managers),
    )


# ---------- for seeds and tests ----------


def make_owner(db: Session, user: User, status: S = S.ACTIVE) -> StoreOwnerProfile:
    """Give a STORE_OWNER account its profile (no-op if it has one). Inside the caller's transaction."""
    profile = db.get(StoreOwnerProfile, user.id)
    if profile is None:
        profile = StoreOwnerProfile(user_id=user.id, account_status=status)
        db.add(profile)
        _record_status(db, user.id, None, status, "Created by the seed", None)
        db.flush()
    return profile


def give_store(db: Session, owner: User, store: Restaurant, primary: bool = True) -> None:
    """Seed/test helper: assign a store directly (inside the caller's transaction)."""
    make_owner(db, owner)
    if primary:
        db.execute(
            update(StoreManagerAssignment)
            .where(StoreManagerAssignment.store_id == store.id, StoreManagerAssignment.is_primary)
            .values(is_primary=False)
        )
    db.execute(
        delete(StoreManagerAssignment).where(
            StoreManagerAssignment.store_id == store.id, StoreManagerAssignment.manager_id == owner.id
        )
    )
    db.add(StoreManagerAssignment(manager_id=owner.id, store_id=store.id, is_primary=primary))
    _event(db, store.id, owner.id, AssignmentAction.ASSIGNED, "Seed", None)
    if primary:
        _event(db, store.id, owner.id, AssignmentAction.PRIMARY_SET, "Seed", None)
    db.flush()
