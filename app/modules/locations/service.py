"""Find a place by pincode or by name, and list the cities with stores.

Search rules:
  - digits: pincodes starting with them ("5600" -> Bengaluru's 5600xx);
  - text: localities, district or state containing it (trigram index), best
    match first. If nothing contains it, the closest spellings (pg_trgm word
    similarity), so "koramangla" still finds Koramangala.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFound
from app.modules.locations.model import Pincode
from app.modules.locations.schema import CityOut, PlaceOut
from app.modules.restaurants.model import Restaurant


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def place(p: Pincode) -> PlaceOut:
    return PlaceOut(
        pincode=p.pincode,
        area=p.area,
        district=p.district,
        state=p.state,
        latitude=p.latitude,
        longitude=p.longitude,
        approximate=p.approximate,
        label=f"{p.area}, {p.district} {p.pincode}",
    )


def by_pincode(db: Session, pincode: str) -> PlaceOut:
    p = db.get(Pincode, pincode)
    if p is None:
        raise NotFound(f"No such pincode: {pincode}")
    return place(p)


def search(db: Session, q: str, limit: int = 10) -> list[PlaceOut]:
    q = " ".join(q.split()).lower()
    if not q:
        return []
    if q.isdigit():
        rows = db.execute(
            select(Pincode).where(Pincode.pincode.startswith(q[:6])).order_by(Pincode.pincode).limit(limit)
        ).scalars()
        return [place(p) for p in rows]
    score = func.word_similarity(q, Pincode.search_text)
    starts = func.lower(Pincode.area).startswith(q)
    rows = list(
        db.execute(
            select(Pincode)
            .where(Pincode.search_text.ilike(f"%{_escape_like(q)}%", escape="\\"))
            .order_by(starts.desc(), score.desc(), Pincode.approximate, Pincode.pincode)
            .limit(limit)
        ).scalars()
    )
    if not rows and len(q) >= 4:  # a typo: closest spellings
        rows = list(
            db.execute(
                select(Pincode)
                .where(Pincode.search_text.op("%>")(q))
                .order_by(score.desc(), Pincode.pincode)
                .limit(limit)
            ).scalars()
        )
    return [place(p) for p in rows]


def cities(db: Session) -> list[CityOut]:
    rows = db.execute(
        select(
            Restaurant.city,
            func.min(Pincode.state),
            func.count(),
            func.avg(Restaurant.latitude),
            func.avg(Restaurant.longitude),
            func.min(Restaurant.pincode),
        )
        .outerjoin(Pincode, Pincode.pincode == Restaurant.pincode)
        .where(Restaurant.city.is_not(None), Restaurant.latitude.is_not(None))
        .group_by(Restaurant.city)
        .order_by(func.count().desc(), Restaurant.city)
    ).all()
    return [
        CityOut(city=c, state=s or "", stores=n, latitude=round(lat, 6), longitude=round(lng, 6), pincode=pin)
        for c, s, n, lat, lng, pin in rows
    ]
