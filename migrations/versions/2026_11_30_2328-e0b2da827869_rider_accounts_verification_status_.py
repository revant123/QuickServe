"""rider accounts: rider IDs, account status, verification, status history, phone

Phase 1 of rider management.

- users.phone: optional, unique, normalized (+919876543210); riders need one.
- rider_profiles gains:
    rider_code      QSR-1001, QSR-1002, ... from a sequence (no two the same, even at once)
    account_status  PENDING_VERIFICATION / ACTIVE / SUSPENDED / DEACTIVATED;
                    only ACTIVE riders go online, get offers or take trips
    joined_at       when they became a rider
- rider_verifications: one row per rider; document TYPE and LAST 4 only.
- rider_status_changes: append-only history of account status changes.

Existing riders (the demo rider, the demo fleet) keep working: they become
ACTIVE and VERIFIED here, and that is recorded in the history as a system
change. New rider profiles start PENDING_VERIFICATION.

Revision ID: e0b2da827869
Revises: b5853ab34f9d
Create Date: 2026-11-30 23:28:39.441486

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e0b2da827869'
down_revision: Union[str, Sequence[str], None] = 'b5853ab34f9d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACCOUNT = postgresql.ENUM('PENDING_VERIFICATION', 'ACTIVE', 'SUSPENDED', 'DEACTIVATED', name='rider_account_status')
VERIFICATION = postgresql.ENUM('NOT_SUBMITTED', 'PENDING', 'VERIFIED', 'REJECTED', name='rider_verification_status')
DOCUMENT = postgresql.ENUM('DRIVING_LICENCE', 'AADHAAR', 'PAN', 'VOTER_ID', 'PASSPORT', name='rider_document_type')


def _no_create(e):
    return postgresql.ENUM(*e.enums, name=e.name, create_type=False)


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()
    for e in (ACCOUNT, VERIFICATION, DOCUMENT):
        e.create(bind, checkfirst=True)
    op.execute("CREATE SEQUENCE rider_code_seq START 1001")

    # users.phone
    op.add_column('users', sa.Column('phone', sa.String(length=16), nullable=True))
    op.create_unique_constraint(op.f('uq_users_phone'), 'users', ['phone'])

    # rider_profiles: existing rows get codes in the order they joined, and ACTIVE
    op.add_column('rider_profiles', sa.Column('rider_code', sa.String(length=12), nullable=True))
    op.add_column('rider_profiles', sa.Column('account_status', _no_create(ACCOUNT), server_default=sa.text("'ACTIVE'"), nullable=False))
    op.add_column('rider_profiles', sa.Column('joined_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.execute(
        """
        UPDATE rider_profiles p SET joined_at = u.created_at
        FROM users u WHERE u.id = p.user_id
        """
    )
    op.execute(
        """
        UPDATE rider_profiles p SET rider_code = 'QSR-' || nextval('rider_code_seq')
        FROM (SELECT user_id FROM rider_profiles ORDER BY joined_at, user_id) o
        WHERE o.user_id = p.user_id
        """
    )
    op.alter_column('rider_profiles', 'rider_code', nullable=False, server_default=sa.text("'QSR-' || nextval('rider_code_seq')"))
    op.execute("ALTER SEQUENCE rider_code_seq OWNED BY rider_profiles.rider_code")
    op.alter_column('rider_profiles', 'account_status', server_default=sa.text("'PENDING_VERIFICATION'"))
    op.create_unique_constraint(op.f('uq_rider_profiles_rider_code'), 'rider_profiles', ['rider_code'])

    op.create_table('rider_verifications',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('status', _no_create(VERIFICATION), server_default=sa.text("'NOT_SUBMITTED'"), nullable=False),
    sa.Column('document_type', _no_create(DOCUMENT), nullable=True),
    sa.Column('document_last4', sa.String(length=4), nullable=True),
    sa.Column('vehicle_number', sa.String(length=15), nullable=True),
    sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewed_by', sa.Uuid(), nullable=True),
    sa.Column('rejection_reason', sa.String(length=300), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("document_last4 ~ '^[0-9A-Z]{4}$'", name=op.f('ck_rider_verifications_document_last4_format')),
    sa.CheckConstraint("vehicle_number ~ '^[0-9A-Z]{4,15}$'", name=op.f('ck_rider_verifications_vehicle_number_format')),
    sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], name=op.f('fk_rider_verifications_reviewed_by_users')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_rider_verifications_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_rider_verifications'))
    )
    op.create_table('rider_status_changes',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('from_status', _no_create(ACCOUNT), nullable=True),
    sa.Column('to_status', _no_create(ACCOUNT), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('changed_by', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['changed_by'], ['users.id'], name=op.f('fk_rider_status_changes_changed_by_users')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_rider_status_changes_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rider_status_changes'))
    )
    op.create_index(op.f('ix_rider_status_changes_user_id'), 'rider_status_changes', ['user_id'], unique=False)

    # Riders who were already working: verified and active, and the history says why.
    op.execute(
        """
        INSERT INTO rider_verifications (user_id, status, reviewed_at)
        SELECT user_id, 'VERIFIED', now() FROM rider_profiles
        """
    )
    op.execute(
        """
        INSERT INTO rider_status_changes (id, user_id, from_status, to_status, reason)
        SELECT gen_random_uuid(), user_id, NULL, 'ACTIVE',
               'Already riding before rider verification was introduced'
        FROM rider_profiles
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_rider_status_changes_user_id'), table_name='rider_status_changes')
    op.drop_table('rider_status_changes')
    op.drop_table('rider_verifications')
    op.drop_constraint(op.f('uq_rider_profiles_rider_code'), 'rider_profiles', type_='unique')
    op.drop_column('rider_profiles', 'joined_at')
    op.drop_column('rider_profiles', 'account_status')
    op.drop_column('rider_profiles', 'rider_code')  # drops the sequence it owns
    op.drop_constraint(op.f('uq_users_phone'), 'users', type_='unique')
    op.drop_column('users', 'phone')
    bind = op.get_bind()
    for e in (DOCUMENT, VERIFICATION, ACCOUNT):
        e.drop(bind, checkfirst=True)
