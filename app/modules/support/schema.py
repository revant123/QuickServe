import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.modules.support.model import TicketCategory, TicketStatus


class TicketCreate(BaseModel):
    order_id: uuid.UUID | None = None
    category: TicketCategory
    description: str = Field(min_length=5, max_length=1000)


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_id: uuid.UUID | None
    category: TicketCategory
    status: TicketStatus
    description: str
    source: str
    resolution_note: str | None
    created_at: datetime
    updated_at: datetime


class AdminTicketOut(TicketOut):
    customer_id: uuid.UUID
    customer_name: str
    restaurant_name: str | None


class TicketUpdate(BaseModel):
    status: TicketStatus
    note: str | None = Field(default=None, max_length=500)
