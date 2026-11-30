"""role changes audit

An append-only record of admins switching an account between customer and
rider (users/admin.py). The columns reuse the existing user_role enum type,
so create_type=False: the type already exists (the users table made it), and
creating it again would fail.

Revision ID: b5853ab34f9d
Revises: 7c1f3a9d2b64
Create Date: 2026-11-30 10:28:39.289160

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

USER_ROLE = postgresql.ENUM('CUSTOMER', 'RESTAURANT_OWNER', 'RIDER', 'ADMIN', name='user_role', create_type=False)


# revision identifiers, used by Alembic.
revision: str = 'b5853ab34f9d'
down_revision: Union[str, Sequence[str], None] = '7c1f3a9d2b64'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('role_changes',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('changed_by', sa.Uuid(), nullable=False),
    sa.Column('from_role', USER_ROLE, nullable=False),
    sa.Column('to_role', USER_ROLE, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['changed_by'], ['users.id'], name=op.f('fk_role_changes_changed_by_users')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_role_changes_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_role_changes'))
    )
    op.create_index(op.f('ix_role_changes_user_id'), 'role_changes', ['user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_role_changes_user_id'), table_name='role_changes')
    op.drop_table('role_changes')
