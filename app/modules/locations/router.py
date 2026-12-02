"""Where should we deliver? Public, read-only lookups over India's pincodes."""

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.locations import service
from app.modules.locations.schema import CityOut, PlaceOut

router = APIRouter(prefix="/locations", tags=["locations"])
CACHE = "public, max-age=86400"  # reference data: changes only with a new directory release


@router.get("/search", response_model=list[PlaceOut])
def search(
    response: Response,
    q: str = Query(
        min_length=1, max_length=60, description="A pincode (or its first digits) or an area, district or state"
    ),
    limit: int = Query(10, ge=1, le=25),
    db: Session = Depends(get_db),
):
    """Anyone. All ~19,300 Indian pincodes, from the Department of Posts' directory."""
    response.headers["Cache-Control"] = CACHE
    return service.search(db, q, limit)


@router.get("/pincodes/{pincode}", response_model=PlaceOut)
def pincode(response: Response, pincode: str = Path(pattern=r"^[1-8][0-9]{5}$"), db: Session = Depends(get_db)):
    """Anyone. One pincode: its area, district, state and a location."""
    response.headers["Cache-Control"] = CACHE
    return service.by_pincode(db, pincode)


@router.get("/cities", response_model=list[CityOut])
def cities(db: Session = Depends(get_db)):
    """Anyone. The cities that have QuickServe stores, busiest first."""
    return service.cities(db)
