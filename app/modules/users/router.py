import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user, require_roles
from app.modules.users import admin, service
from app.modules.users.model import Role, User
from app.modules.users.schema import AdminUserOut, RoleChangeIn, UserCreate, UserOut

router = APIRouter(tags=["users"])


@router.post("/users", response_model=UserOut, status_code=201)
def register(body: UserCreate, db: Session = Depends(get_db)):
    """Sign up as a customer, restaurant owner or rider. Then log in at /auth/login."""
    return service.register(db, body)


@router.get("/users/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    """Who am I? Handy for checking that your token works."""
    return user


@router.get("/admin/users", response_model=list[AdminUserOut], tags=["admin"])
def find_users(
    q: str | None = Query(default=None, max_length=100, description="Part of a name or email"),
    role: Role | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Find accounts by name or email, newest first."""
    return admin.search(db, q, role, limit)


@router.patch("/admin/users/{user_id}/role", response_model=AdminUserOut, tags=["admin"])
def change_role(
    user_id: uuid.UUID,
    body: RoleChangeIn,
    db: Session = Depends(get_db),
    who: User = Depends(require_roles(Role.ADMIN)),
):
    """Admins. Switch an account between customer and rider. Applies from the
    person's next request. 409 if a customer has an order in progress, a rider
    is carrying a delivery, or the account isn't a customer or rider."""
    return admin.change_role(db, user_id, Role(body.role), who)
