"""rider pickup radius for the "orders near you" board

dispatch_config gains rider_pickup_radius_km (default 5): a rider sees, and can
take, finalized batches from restaurants within this road distance of the
location they chose. A plain ADD COLUMN with a constant default: PostgreSQL 11+
stores the default in the catalogue, so the one-row table isn't rewritten.

Revision ID: 7c1f3a9d2b64
Revises: 5ebd76701ac7
Create Date: 2026-11-30 08:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c1f3a9d2b64'
down_revision: Union[str, Sequence[str], None] = '5ebd76701ac7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'dispatch_config',
        sa.Column('rider_pickup_radius_km', sa.Numeric(precision=4, scale=2), server_default=sa.text('5'), nullable=False),
    )
    op.create_check_constraint(
        op.f('ck_dispatch_config_pickup_radius_positive'), 'dispatch_config', 'rider_pickup_radius_km > 0'
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_dispatch_config_pickup_radius_positive'), 'dispatch_config', type_='check')
    op.drop_column('dispatch_config', 'rider_pickup_radius_km')
