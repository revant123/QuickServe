"""Delivery slots: fixed windows of slot_minutes in the business's time zone.

Slots aren't rows. A slot is pure arithmetic on the clock: 19:00-19:30 IST is
the same window for every restaurant, so there's nothing to create, expire or
clean up. Only a kitchen's capacity for a slot is stored (and only once
someone books it). An order stores the slot it booked (slot_start/slot_end).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core.exceptions import SlotUnavailable, Unprocessable


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime

    def label(self, tz: ZoneInfo) -> str:
        fmt = lambda t: t.astimezone(tz).strftime("%I:%M %p").lstrip("0")  # noqa: E731
        return f"{fmt(self.start)} - {fmt(self.end)}"


def _day_slots(day: date, cfg, tz: ZoneInfo) -> list[Slot]:
    midnight = datetime.combine(day, time.min, tzinfo=tz)
    out = []
    minute = cfg.service_start_minute
    while minute + cfg.slot_minutes <= cfg.service_end_minute:
        start = midnight + timedelta(minutes=minute)
        out.append(Slot(start, start + timedelta(minutes=cfg.slot_minutes)))
        minute += cfg.slot_minutes
    return out


def slot_containing(moment: datetime, cfg, tz: ZoneInfo) -> Slot | None:
    """The slot whose window contains this moment, or the next one if it falls
    outside service hours. None if there's no slot within two days."""
    local = moment.astimezone(tz)
    for day in (local.date(), local.date() + timedelta(days=1), local.date() + timedelta(days=2)):
        for slot in _day_slots(day, cfg, tz):
            if slot.end > moment:
                return slot
    return None


def slots_between(first: Slot, until: datetime, cfg, tz: ZoneInfo) -> list[Slot]:
    """first, and every later slot that starts before `until`."""
    out = [first]
    while True:
        nxt = slot_containing(out[-1].end, cfg, tz)
        if nxt is None or nxt.start >= until or nxt.start <= out[-1].start:
            return out
        out.append(nxt)


def parse_requested(start: datetime, earliest: Slot, cfg, tz: ZoneInfo, now: datetime) -> Slot:
    """The slot a customer asked for by its start time, if it's a real, bookable slot."""
    if start.tzinfo is None:
        raise Unprocessable("delivery_slot_start needs a time zone, e.g. 2026-11-29T19:30:00+05:30")
    slot = slot_containing(start, cfg, tz)
    if slot is None or slot.start != start.astimezone(slot.start.tzinfo):
        raise Unprocessable("That isn't the start of a delivery slot")
    if slot.start < earliest.start:
        # It was bookable when the page loaded; time moved on. Same answer as "full".
        raise SlotUnavailable()
    if slot.start >= now + timedelta(minutes=cfg.booking_horizon_minutes):
        raise Unprocessable("That delivery slot is too far ahead")
    return slot
