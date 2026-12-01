"""rider location history and alerts (Rider Management, phase 3)

- rider_location_pings: where a rider was, recorded only while online or on a
  delivery, at most every few seconds; purged after location_retention_days.
- rider_alerts: automatic investigation signals (route deviation, long stop,
  GPS lost, delayed, completed far away). One open alert per rider, trip and
  kind (a partial unique index). Status reuses rider_report_status.
- rider_alert_events: append-only investigation history.

Revision ID: 8162d2092eed
Revises: d124bff9d746
Create Date: 2026-12-01 02:05:08.925742

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

STATUS = postgresql.ENUM('OPEN', 'INVESTIGATING', 'RESOLVED', 'DISMISSED', name='rider_report_status', create_type=False)


# revision identifiers, used by Alembic.
revision: str = '8162d2092eed'
down_revision: Union[str, Sequence[str], None] = 'd124bff9d746'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('rider_location_pings',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('rider_id', sa.Uuid(), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('accuracy_m', sa.Integer(), nullable=True),
    sa.Column('source', sa.Enum('GPS', 'MANUAL', 'SIMULATED', name='rider_location_source'), nullable=False),
    sa.Column('on_delivery', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.CheckConstraint('accuracy_m IS NULL OR accuracy_m >= 0', name=op.f('ck_rider_location_pings_accuracy_non_negative')),
    sa.ForeignKeyConstraint(['rider_id'], ['users.id'], name=op.f('fk_rider_location_pings_rider_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_location_pings'))
    )
    op.create_index('ix_rider_location_pings_recorded_at', 'rider_location_pings', ['recorded_at'], unique=False)
    op.create_index('ix_rider_location_pings_rider_time', 'rider_location_pings', ['rider_id', sa.literal_column('recorded_at DESC')], unique=False)
    op.create_table('rider_alerts',
    sa.Column('rider_id', sa.Uuid(), nullable=False),
    sa.Column('batch_id', sa.Uuid(), nullable=True),
    sa.Column('order_id', sa.Uuid(), nullable=True),
    sa.Column('kind', sa.Enum('ROUTE_DEVIATION', 'LONG_STOP', 'GPS_LOST', 'DELAYED', 'COMPLETED_FAR', name='rider_alert_kind'), nullable=False),
    sa.Column('status', STATUS, server_default=sa.text("'OPEN'"), nullable=False),
    sa.Column('summary', sa.String(length=300), nullable=False),
    sa.Column('metric', sa.Numeric(precision=8, scale=2), nullable=True),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('still_happening', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('first_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['batch_id'], ['delivery_batches.id'], name=op.f('fk_rider_alerts_batch_id_delivery_batches')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_rider_alerts_order_id_orders')),
    sa.ForeignKeyConstraint(['rider_id'], ['users.id'], name=op.f('fk_rider_alerts_rider_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_alerts'))
    )
    op.create_index('ix_rider_alerts_rider_time', 'rider_alerts', ['rider_id', sa.literal_column('first_seen_at DESC')], unique=False)
    op.create_index('uq_rider_alerts_one_open', 'rider_alerts', ['rider_id', sa.literal_column("coalesce(batch_id, '00000000-0000-0000-0000-000000000000'::uuid)"), sa.literal_column("coalesce(order_id, '00000000-0000-0000-0000-000000000000'::uuid)"), 'kind'], unique=True, postgresql_where=sa.text("status IN ('OPEN', 'INVESTIGATING')"))
    op.create_table('rider_alert_events',
    sa.Column('alert_id', sa.Uuid(), nullable=False),
    sa.Column('from_status', STATUS, nullable=True),
    sa.Column('to_status', STATUS, nullable=False),
    sa.Column('note', sa.String(length=500), nullable=False),
    sa.Column('admin_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['admin_id'], ['users.id'], name=op.f('fk_rider_alert_events_admin_id_users')),
    sa.ForeignKeyConstraint(['alert_id'], ['rider_alerts.id'], name=op.f('fk_rider_alert_events_alert_id_rider_alerts'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_alert_events'))
    )
    op.create_index(op.f('ix_rider_alert_events_alert_id'), 'rider_alert_events', ['alert_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_rider_alert_events_alert_id'), table_name='rider_alert_events')
    op.drop_table('rider_alert_events')
    op.drop_index('uq_rider_alerts_one_open', table_name='rider_alerts', postgresql_where=sa.text("status IN ('OPEN', 'INVESTIGATING')"))
    op.drop_index('ix_rider_alerts_rider_time', table_name='rider_alerts')
    op.drop_table('rider_alerts')
    op.drop_index('ix_rider_location_pings_rider_time', table_name='rider_location_pings')
    op.drop_index('ix_rider_location_pings_recorded_at', table_name='rider_location_pings')
    op.drop_table('rider_location_pings')
    op.execute("DROP TYPE IF EXISTS rider_alert_kind")
    op.execute("DROP TYPE IF EXISTS rider_location_source")
