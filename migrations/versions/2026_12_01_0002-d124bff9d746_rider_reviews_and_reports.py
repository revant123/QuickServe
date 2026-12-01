"""rider reviews and reports (Rider Management, phase 2)

- rider_reviews: one rating (1-5) per delivered order of the rider who
  delivered it; optional comment; optional report (problem category, details,
  status OPEN -> INVESTIGATING -> RESOLVED / DISMISSED).
- rider_report_events: append-only investigation history of a report.
- rider_profiles.rating_sum / rating_count: running totals, updated atomically.

Revision ID: d124bff9d746
Revises: e0b2da827869
Create Date: 2026-12-01 00:02:41.550792

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

REPORT = postgresql.ENUM('OPEN', 'INVESTIGATING', 'RESOLVED', 'DISMISSED', name='rider_report_status', create_type=False)


# revision identifiers, used by Alembic.
revision: str = 'd124bff9d746'
down_revision: Union[str, Sequence[str], None] = 'e0b2da827869'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('rider_reviews',
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('rider_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('rating', sa.SmallInteger(), nullable=False),
    sa.Column('comment', sa.String(length=500), server_default=sa.text("''"), nullable=False),
    sa.Column('problem_category', sa.Enum('LATE', 'RUDE_OR_UNSAFE', 'FOOD_DAMAGED', 'WRONG_ORDER', 'NOT_DELIVERED', 'OTHER', name='rider_problem_category'), nullable=True),
    sa.Column('problem_details', sa.String(length=500), nullable=True),
    sa.Column('report_status', sa.Enum('OPEN', 'INVESTIGATING', 'RESOLVED', 'DISMISSED', name='rider_report_status'), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.CheckConstraint('(problem_category IS NULL) = (report_status IS NULL)', name=op.f('ck_rider_reviews_report_has_status')),
    sa.CheckConstraint('rating BETWEEN 1 AND 5', name=op.f('ck_rider_reviews_rating_range')),
    sa.ForeignKeyConstraint(['customer_id'], ['users.id'], name=op.f('fk_rider_reviews_customer_id_users')),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], name=op.f('fk_rider_reviews_order_id_orders')),
    sa.ForeignKeyConstraint(['rider_id'], ['users.id'], name=op.f('fk_rider_reviews_rider_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_reviews')),
    sa.UniqueConstraint('order_id', name=op.f('uq_rider_reviews_order_id'))
    )
    op.create_index(op.f('ix_rider_reviews_customer_id'), 'rider_reviews', ['customer_id'], unique=False)
    op.create_index('ix_rider_reviews_open_reports', 'rider_reviews', ['created_at'], unique=False, postgresql_where=sa.text("report_status IN ('OPEN', 'INVESTIGATING')"))
    op.create_index('ix_rider_reviews_rider_newest', 'rider_reviews', ['rider_id', sa.literal_column('created_at DESC')], unique=False)
    op.create_table('rider_report_events',
    sa.Column('review_id', sa.Uuid(), nullable=False),
    sa.Column('from_status', REPORT, nullable=True),
    sa.Column('to_status', REPORT, nullable=False),
    sa.Column('note', sa.String(length=500), nullable=False),
    sa.Column('admin_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['admin_id'], ['users.id'], name=op.f('fk_rider_report_events_admin_id_users')),
    sa.ForeignKeyConstraint(['review_id'], ['rider_reviews.id'], name=op.f('fk_rider_report_events_review_id_rider_reviews'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_report_events'))
    )
    op.create_index(op.f('ix_rider_report_events_review_id'), 'rider_report_events', ['review_id'], unique=False)
    op.add_column('rider_profiles', sa.Column('rating_sum', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('rider_profiles', sa.Column('rating_count', sa.Integer(), server_default=sa.text('0'), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('rider_profiles', 'rating_count')
    op.drop_column('rider_profiles', 'rating_sum')
    op.drop_index(op.f('ix_rider_report_events_review_id'), table_name='rider_report_events')
    op.drop_table('rider_report_events')
    op.drop_index('ix_rider_reviews_rider_newest', table_name='rider_reviews')
    op.drop_index('ix_rider_reviews_open_reports', table_name='rider_reviews', postgresql_where=sa.text("report_status IN ('OPEN', 'INVESTIGATING')"))
    op.drop_index(op.f('ix_rider_reviews_customer_id'), table_name='rider_reviews')
    op.drop_table('rider_reviews')
    op.execute("DROP TYPE IF EXISTS rider_report_status")
    op.execute("DROP TYPE IF EXISTS rider_problem_category")
