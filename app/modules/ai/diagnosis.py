"""Why is this order where it is? A deterministic answer the assistant explains.

The model never works out a delay itself: it gets these findings, with every
time and minute count already computed here and in local time, and puts them
into words. That keeps the numbers right (no LLM arithmetic) and makes the
logic unit-testable without any model.

Pure function: everything comes in as an OrderSnapshot, including "now" (the
database clock), so a test can ask "what would we say at 7:42 PM?".
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from app.modules.delivery.model import BatchStatus
from app.modules.delivery.progress import DeliveryProgress
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.state_machine import CUSTOMER_CANCELLABLE, TERMINAL

# A kitchen running this much over its usual prep time is "slow", not noise.
KITCHEN_GRACE_MINUTES = 5
# A READY order waiting this long for a rider deserves a mention.
RIDER_WAIT_MINUTES = 10


@dataclass(frozen=True)
class OrderSnapshot:
    status: S
    restaurant_name: str
    avg_prep_minutes: int
    created_at: datetime
    pay_by: datetime | None
    accept_by: datetime | None
    slot_start: datetime | None
    slot_end: datetime | None  # the promised "deliver by"
    cancel_reason: str | None
    paid: bool
    entered: dict[S, datetime]  # when the order entered each status (from its timeline)
    delivery: DeliveryProgress
    now: datetime
    tz: ZoneInfo
    for_admin: bool = False
    rider_stale_minutes: int = 20
    extra: dict = field(default_factory=dict)


class Finding(BaseModel):
    code: str  # stable, for tests and the UI: KITCHEN_SLOW, NO_RIDER_YET, ...
    text: str  # one plain sentence with the numbers already in it


class Diagnosis(BaseModel):
    status: str
    stage: str  # plain words: "being prepared"
    now_local: str
    promised_by_local: str | None
    is_late: bool
    minutes_late: int | None
    findings: list[Finding]  # most relevant first
    likely_cause: str | None  # the code of the main reason, if it's late or stuck
    # What the customer can do now, decided by the business rules, not the model.
    options: list[str]


def _local(t: datetime | None, tz: ZoneInfo) -> str | None:
    return t.astimezone(tz).strftime("%I:%M %p").lstrip("0") if t else None


def _minutes(a: datetime, b: datetime) -> int:
    """Whole minutes from a to b (negative if b is earlier)."""
    return int((b - a) / timedelta(minutes=1))


def diagnose(s: OrderSnapshot) -> Diagnosis:
    f: list[Finding] = []
    cause: str | None = None
    stage = s.status.value.replace("_", " ").lower()
    promised = s.slot_end
    late = promised is not None and s.status not in TERMINAL and s.now > promised
    minutes_late = _minutes(promised, s.now) if late else None

    if s.status is S.PLACED:
        stage = "waiting for payment"
        if s.pay_by and s.now > s.pay_by:
            f.append(
                Finding(
                    code="PAYMENT_EXPIRED",
                    text="The time to pay has passed; the order will be cancelled automatically.",
                )
            )
            cause = "PAYMENT_EXPIRED"
        else:
            f.append(Finding(code="AWAITING_PAYMENT", text=f"Payment is still needed, by {_local(s.pay_by, s.tz)}."))

    elif s.status is S.PAID:
        stage = "waiting for the restaurant to accept"
        if s.accept_by and s.now > s.accept_by:
            f.append(
                Finding(
                    code="RESTAURANT_NOT_ACCEPTING",
                    text=f"{s.restaurant_name} hasn't accepted the order in time (it had until {_local(s.accept_by, s.tz)}). "
                    "The system will reject it and refund the payment automatically.",
                )
            )
            cause = "RESTAURANT_NOT_ACCEPTING"
        else:
            f.append(
                Finding(
                    code="AWAITING_ACCEPTANCE",
                    text=f"Paid. {s.restaurant_name} has until {_local(s.accept_by, s.tz)} to accept it.",
                )
            )

    elif s.status in (S.ACCEPTED, S.PREPARING):
        stage = "being prepared"
        since = s.entered.get(S.ACCEPTED) or s.entered.get(S.PREPARING) or s.created_at
        expected_ready = since + timedelta(minutes=s.avg_prep_minutes)
        over = _minutes(expected_ready, s.now)
        if over > KITCHEN_GRACE_MINUTES:
            f.append(
                Finding(
                    code="KITCHEN_SLOW",
                    text=f"The kitchen started at {_local(since, s.tz)} and usually needs about {s.avg_prep_minutes} minutes; "
                    f"it's {over} minutes past that and the food isn't marked ready yet.",
                )
            )
            cause = "KITCHEN_SLOW"
        else:
            f.append(
                Finding(
                    code="KITCHEN_ON_TRACK",
                    text=f"The kitchen started at {_local(since, s.tz)}; food is usually ready around {_local(expected_ready, s.tz)}.",
                )
            )

    elif s.status is S.READY:
        stage = "ready, waiting for a rider"
        ready_at = s.entered.get(S.READY) or s.now
        waiting = _minutes(ready_at, s.now)
        d = s.delivery
        if d.batch_status is None:
            f.append(
                Finding(
                    code="NOT_GROUPED_YET",
                    text=f"Food has been ready for {waiting} minutes and is being matched to a delivery trip.",
                )
            )
            cause = "NO_RIDER_YET" if waiting >= RIDER_WAIT_MINUTES else None
        elif d.batch_status is BatchStatus.PENDING:
            if d.offer_waiting:
                f.append(
                    Finding(
                        code="OFFERED_TO_RIDER",
                        text="The delivery has been offered to a nearby rider, waiting for them to accept.",
                    )
                )
            else:
                f.append(
                    Finding(
                        code="NO_RIDER_YET",
                        text="No rider has taken the delivery yet; it is offered again as riders become free.",
                    )
                )
            if d.offers_declined:
                n = d.offers_declined
                f.append(
                    Finding(
                        code="RIDERS_DECLINED",
                        text=f"{n} rider{'s' if n != 1 else ''} didn't take it (declined or didn't answer in time).",
                    )
                )
            if waiting >= RIDER_WAIT_MINUTES or d.offers_declined:
                cause = "NO_RIDER_YET"
        else:  # ASSIGNED
            f.append(
                Finding(
                    code="RIDER_ASSIGNED",
                    text=f"A rider accepted the delivery at {_local(d.accepted_at, s.tz)} and is on the way to the restaurant.",
                )
            )
        if d.drops_in_trip > 1 and d.drop_number:
            f.append(
                Finding(
                    code="SHARED_TRIP", text=f"It is drop {d.drop_number} of {d.drops_in_trip} on the rider's trip."
                )
            )

    elif s.status is S.OUT_FOR_DELIVERY:
        stage = "on the way"
        d = s.delivery
        picked = s.entered.get(S.OUT_FOR_DELIVERY)
        if picked:
            f.append(Finding(code="PICKED_UP", text=f"Picked up at {_local(picked, s.tz)}."))
        if d.planned_arrival:
            behind = _minutes(d.planned_arrival, s.now)
            if behind > 0:
                f.append(
                    Finding(
                        code="PAST_PLANNED_ARRIVAL",
                        text=f"The planned arrival was {_local(d.planned_arrival, s.tz)}; it's {behind} minutes past that.",
                    )
                )
                cause = "RUNNING_LATE_ON_ROAD"
            else:
                f.append(
                    Finding(code="PLANNED_ARRIVAL", text=f"Planned to arrive around {_local(d.planned_arrival, s.tz)}.")
                )
        if d.drops_in_trip > 1 and d.drop_number and d.drop_number > 1:
            f.append(
                Finding(
                    code="SHARED_TRIP",
                    text=f"It is drop {d.drop_number} of {d.drops_in_trip} on the rider's trip, so another order is delivered first.",
                )
            )
        if s.for_admin:
            if d.rider_last_seen_at is None:
                f.append(Finding(code="NO_LOCATION", text="The rider's app hasn't sent a location during this trip."))
            else:
                age = _minutes(d.rider_last_seen_at, s.now)
                if age >= s.rider_stale_minutes:
                    f.append(
                        Finding(
                            code="LOCATION_STALE",
                            text=f"The rider's app last reported {age} minutes ago. That can be a dead phone, weak signal or "
                            "an app in the background; it is not evidence of a problem on its own.",
                        )
                    )

    elif s.status is S.DELIVERED:
        stage = "delivered"
        at = s.entered.get(S.DELIVERED)
        if at and promised:
            over = _minutes(promised, at)
            text = f"Delivered at {_local(at, s.tz)}" + (
                f", {over} minutes after the promised {_local(promised, s.tz)}." if over > 0 else ", on time."
            )
            f.append(Finding(code="DELIVERED_LATE" if over > 0 else "DELIVERED_ON_TIME", text=text))
        elif at:
            f.append(Finding(code="DELIVERED", text=f"Delivered at {_local(at, s.tz)}."))

    else:  # CANCELLED, REJECTED, PAYMENT_FAILED
        stage = {
            S.CANCELLED: "cancelled",
            S.REJECTED: "rejected by the restaurant",
            S.PAYMENT_FAILED: "payment failed",
        }[s.status]
        why = f" Reason given: {s.cancel_reason}" if s.cancel_reason else ""
        refund = " The payment was refunded." if s.paid and s.status is not S.PAYMENT_FAILED else ""
        f.append(Finding(code="ENDED", text=f"The order was {stage}.{why}{refund}"))

    if late:
        f.insert(
            0,
            Finding(
                code="PAST_PROMISED_TIME",
                text=f"It was promised by {_local(promised, s.tz)} and is now {minutes_late} minutes past that.",
            ),
        )

    options: list[str] = []
    if s.status in CUSTOMER_CANCELLABLE:
        options.append("cancel")  # the customer may cancel it themselves right now
    if s.status not in TERMINAL:
        options.append("wait")
    if late or cause:
        options.append("contact_support")

    return Diagnosis(
        status=s.status.value,
        stage=stage,
        now_local=_local(s.now, s.tz),
        promised_by_local=_local(promised, s.tz),
        is_late=late,
        minutes_late=minutes_late,
        findings=f,
        likely_cause=cause or ("PAST_PROMISED_TIME" if late else None),
        options=options,
    )
