import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth.dependencies import require_roles
from app.modules.support import service
from app.modules.support.model import TicketStatus
from app.modules.support.schema import AdminTicketOut, TicketCreate, TicketOut, TicketUpdate
from app.modules.users.model import Role, User

router = APIRouter(tags=["support"])
customers_only = require_roles(Role.CUSTOMER)
admin_only = require_roles(Role.ADMIN)


@router.post("/support/tickets", response_model=TicketOut, status_code=201)
def open_ticket(body: TicketCreate, db: Session = Depends(get_db), user: User = Depends(customers_only)):
    """Open a ticket (or get the open one for the same order and topic)."""
    ticket, _ = service.open_ticket(db, user, body.category, body.description, body.order_id, source="app")
    return ticket


@router.get("/support/tickets", response_model=list[TicketOut])
def my_tickets(db: Session = Depends(get_db), user: User = Depends(customers_only)):
    return service.my_tickets(db, user)


@router.get("/admin/support/tickets", response_model=list[AdminTicketOut], tags=["admin: support"])
def all_tickets(
    status: TicketStatus | None = Query(None), db: Session = Depends(get_db), _: User = Depends(admin_only)
):
    return service.admin_list(db, status)


@router.patch("/admin/support/tickets/{ticket_id}", response_model=TicketOut, tags=["admin: support"])
def update_ticket(
    ticket_id: uuid.UUID, body: TicketUpdate, db: Session = Depends(get_db), admin: User = Depends(admin_only)
):
    return service.update(db, ticket_id, body.status, body.note, admin)
