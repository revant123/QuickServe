"""India's pincodes: reference data for "where should we deliver?".

Loaded by a migration from migrations/data/india_pincodes.csv.gz, built by
scripts/build_pincodes.py from the Department of Posts' All India Pincode
Directory (data.gov.in, GODL-India). ~19,300 pincodes in all 36 states and
union territories. Read-only for the app.
"""

from decimal import Decimal

from sqlalchemy import CHAR, Boolean, Computed, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Pincode(Base):
    __tablename__ = "pincodes"

    pincode: Mapped[str] = mapped_column(CHAR(6), primary_key=True)
    area: Mapped[str] = mapped_column(String(80))  # the main post office's locality
    localities: Mapped[str] = mapped_column(String(300))  # up to twelve, for search
    district: Mapped[str] = mapped_column(String(60))
    state: Mapped[str] = mapped_column(String(60))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    # True when the source had no usable coordinates for this pincode and we used
    # its district's centre (or a placeholder shared by many pincodes was found).
    approximate: Mapped[bool] = mapped_column(Boolean, default=False)
    # Lower-cased text for "type an area" search; kept in step by PostgreSQL.
    search_text: Mapped[str] = mapped_column(
        String(500), Computed("lower(localities || ' ' || district || ' ' || state)", persisted=True)
    )

    __table_args__ = (
        # Trigram index: ILIKE '%kora%' and typo-tolerant matching stay fast (pg_trgm, Phase 12).
        Index(
            "ix_pincodes_search_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
    )
