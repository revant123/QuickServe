from decimal import Decimal

from pydantic import BaseModel


class PlaceOut(BaseModel):
    pincode: str
    area: str
    district: str
    state: str
    latitude: Decimal
    longitude: Decimal
    approximate: bool  # the source had no precise location: the district's centre
    label: str  # "Koramangala I Block, Bengaluru Urban 560034"


class CityOut(BaseModel):
    """A city with QuickServe stores, and a point in it to start browsing from."""

    city: str
    state: str
    stores: int
    latitude: Decimal
    longitude: Decimal
    pincode: str | None
