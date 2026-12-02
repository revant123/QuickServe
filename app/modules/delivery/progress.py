"""Where one order is in the delivery pipeline: grouped into a trip yet?
offered to a rider? accepted? when is it planned to reach the door?

A small public interface for other modules (the AI order assistant uses it),
so they never read the batch and assignment tables themselves. It does no
permission check: callers pass an order they have already been allowed to see
(orders.service.get_order does that check).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.delivery.model import (
    AssignmentStatus,
    BatchStatus,
    DeliveryBatch,
    DeliveryBatchOrder,
    RiderAssignment,
    RiderProfile,
)
from app.modules.orders.model import Order


@dataclass(frozen=True)
class DeliveryProgress:
    batch_status: BatchStatus | None  # None: not grouped into a trip yet
    batch_created_at: datetime | None
    planned_arrival: datetime | None  # the planner's ETA at this customer's door
    drop_number: int | None  # 1 = first door on the trip
    drops_in_trip: int
    offers_made: int  # riders this trip was offered to
    offers_declined: int  # declined or not answered in time
    offer_waiting: bool  # an offer is out now, waiting for an answer
    accepted_at: datetime | None
    # When the assigned rider's app last reported in. Location freshness only,
    # never the location: callers show it to admins, not customers.
    rider_last_seen_at: datetime | None


NOT_GROUPED = DeliveryProgress(None, None, None, None, 0, 0, 0, False, None, None)


def for_order(db: Session, order: Order) -> DeliveryProgress:
    row = db.execute(
        select(DeliveryBatchOrder, DeliveryBatch)
        .join(DeliveryBatch, DeliveryBatch.id == DeliveryBatchOrder.batch_id)
        .where(
            DeliveryBatchOrder.order_id == order.id,
            DeliveryBatchOrder.released_at.is_(None),
            DeliveryBatch.status != BatchStatus.CANCELLED,
        )
        .order_by(DeliveryBatch.created_at.desc())
        .limit(1)
    ).first()
    if row is None:
        return NOT_GROUPED
    stop, batch = row
    drops = db.scalar(
        select(func.count())
        .select_from(DeliveryBatchOrder)
        .where(DeliveryBatchOrder.batch_id == batch.id, DeliveryBatchOrder.released_at.is_(None))
    )
    offers = db.execute(
        select(RiderAssignment.status, RiderAssignment.accepted_at, RiderAssignment.rider_id).where(
            RiderAssignment.batch_id == batch.id
        )
    ).all()
    declined = {AssignmentStatus.REJECTED, AssignmentStatus.EXPIRED, AssignmentStatus.CANCELLED}
    accepted = [o for o in offers if o.status in (AssignmentStatus.ACCEPTED, AssignmentStatus.COMPLETED)]
    rider_id: uuid.UUID | None = order.rider_id or (accepted[0].rider_id if accepted else None)
    last_seen = (
        db.scalar(select(RiderProfile.last_seen_at).where(RiderProfile.user_id == rider_id)) if rider_id else None
    )
    return DeliveryProgress(
        batch_status=batch.status,
        batch_created_at=batch.created_at,
        planned_arrival=stop.eta_at,
        drop_number=stop.sequence,
        drops_in_trip=drops or 1,
        offers_made=len(offers),
        offers_declined=sum(1 for o in offers if o.status in declined),
        offer_waiting=any(o.status is AssignmentStatus.OFFERED for o in offers),
        accepted_at=accepted[0].accepted_at if accepted else None,
        rider_last_seen_at=last_seen,
    )
