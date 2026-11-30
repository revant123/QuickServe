"""Reading the operations team's settings (the dispatch_config row)."""

from zoneinfo import ZoneInfo

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.modules.delivery.model import DispatchConfig
from app.modules.delivery.planning import Point, Rules, Travel, make_travel
from app.modules.pricing.geo import straight_line_km


def get_config(db: Session) -> DispatchConfig:
    """The settings row. The migration inserts it; if someone deleted it, the
    defaults come back rather than every checkout failing."""
    row = db.get(DispatchConfig, 1)
    if row is None:
        db.execute(insert(DispatchConfig).values(id=1).on_conflict_do_nothing())
        row = db.get(DispatchConfig, 1)
    return row


def business_tz(settings: Settings | None = None) -> ZoneInfo:
    return ZoneInfo((settings or get_settings()).pricing_timezone)


def rules(cfg: DispatchConfig, max_rider_capacity: int | None = None) -> Rules:
    size = cfg.max_batch_orders if max_rider_capacity is None else min(cfg.max_batch_orders, max_rider_capacity)
    return Rules(
        max_batch_orders=max(1, size),
        batch_radius_km=float(cfg.batch_radius_km),
        max_extra_minutes=float(cfg.max_extra_minutes),
        max_route_minutes=float(cfg.max_route_minutes),
        handover_minutes=float(cfg.handover_minutes),
    )


def travel(cfg: DispatchConfig, settings: Settings | None = None) -> Travel:
    return make_travel(cfg.rider_speed_kmph, (settings or get_settings()).road_detour_factor)


def assumed_minutes(cfg: DispatchConfig) -> float:
    """Ride time to the restaurant for an online rider whose location we don't know."""
    return float(cfg.assumed_rider_distance_km) / float(cfg.rider_speed_kmph) * 60


def road_km(a: Point, b: Point, settings: Settings | None = None) -> float:
    """Estimated road distance: the straight line x the detour factor, as pricing
    and travel times estimate it. Used for the rider's pickup radius."""
    return straight_line_km(a[0], a[1], b[0], b[1]) * float((settings or get_settings()).road_detour_factor)
