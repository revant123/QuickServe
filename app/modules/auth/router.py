from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.client_ip import client_ip
from app.core.config import get_settings
from app.core.security import TokenClaims
from app.database.session import get_db
from app.modules.auth import revocation, service
from app.modules.auth.dependencies import get_current_user, get_token_claims
from app.modules.users.model import User

router = APIRouter(prefix="/auth", tags=["auth"])


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in_minutes: int


@router.post("/login", response_model=TokenOut)
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Log in with your email (in the `username` field) and password.

    This uses the standard OAuth2 password form, which is what makes the
    "Authorize" button in Swagger UI work. Send the token you get back as the
    header `Authorization: Bearer <access_token>` on later requests.
    After 5 wrong passwords for one email (20 from one IP) in 15 minutes,
    login answers 429 Too Many Requests until the window ends.
    """
    token = service.login(db, form.username, form.password, client_ip(request))
    return TokenOut(access_token=token, expires_in_minutes=get_settings().access_token_expire_minutes)


@router.post("/logout", status_code=204, response_class=Response)
def logout(claims: TokenClaims = Depends(get_token_claims)):
    """Invalidate the token you're using right now. Other devices stay logged in."""
    revocation.revoke(claims)
    return Response(status_code=204)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/change-password", status_code=204, response_class=Response)
def change_password(
    body: PasswordChangeIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Anyone logged in: choose a new password (needs the current one). Accounts an
    admin created with a one-time password must do this before anything else."""
    service.change_password(db, user, body.current_password, body.new_password, client_ip(request))
    return Response(status_code=204)
