"""store owners and store manager assignments

- The management role RESTAURANT_OWNER is renamed to STORE_OWNER in place
  (ALTER TYPE ... RENAME VALUE): the same role and the same accounts, no copy.
- store_manager_assignments: which store owner may manage which restaurant.
  Unique per (manager, store); at most one primary per store (partial unique
  index). Every restaurant's existing owner becomes its primary manager.
- restaurants.owner_id is dropped afterwards, so assignments are the single
  source of truth for who may manage a store.
- store_owner_profiles (QSO- code from store_owner_code_seq, account status,
  optional avatar), with append-only store_owner_status_changes and
  store_assignment_events.
- users.must_change_password for accounts an admin creates with a one-time password.

Downgrade puts owner_id back from each store's primary manager (or, for a store
without one, the last manager recorded for it) and renames the role back.

Revision ID: 27cacaa1e5d8
Revises: 8162d2092eed
Create Date: 2026-12-01 08:57:57.526417

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

STATUS = postgresql.ENUM('ACTIVE', 'SUSPENDED', 'DEACTIVATED', name='store_owner_account_status', create_type=False)
ACTION = postgresql.ENUM('ASSIGNED', 'REMOVED', 'PRIMARY_SET', 'PRIMARY_UNSET', name='store_assignment_action', create_type=False)


# revision identifiers, used by Alembic.
revision: str = '27cacaa1e5d8'
down_revision: Union[str, Sequence[str], None] = '8162d2092eed'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TYPE user_role RENAME VALUE 'RESTAURANT_OWNER' TO 'STORE_OWNER'")
    op.execute("CREATE SEQUENCE store_owner_code_seq START WITH 1001")
    STATUS.create(op.get_bind(), checkfirst=False)
    ACTION.create(op.get_bind(), checkfirst=False)
    op.add_column('users', sa.Column('must_change_password', sa.Boolean(), server_default=sa.text('false'), nullable=False))

    op.create_table('store_owner_profiles',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('owner_code', sa.String(length=12), server_default=sa.text("'QSO-' || nextval('store_owner_code_seq')"), nullable=False),
    sa.Column('account_status', STATUS, nullable=False),
    sa.Column('avatar', sa.LargeBinary(), nullable=True),
    sa.Column('avatar_type', sa.String(length=20), nullable=True),
    sa.Column('avatar_updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('(avatar IS NULL) = (avatar_type IS NULL)', name=op.f('ck_store_owner_profiles_avatar_has_type')),
    sa.CheckConstraint('avatar IS NULL OR octet_length(avatar) <= 262144', name=op.f('ck_store_owner_profiles_avatar_max_256kb')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_store_owner_profiles_user_id_users')),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_store_owner_profiles')),
    sa.UniqueConstraint('owner_code', name=op.f('uq_store_owner_profiles_owner_code'))
    )
    op.create_table('store_owner_status_changes',
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('from_status', STATUS, nullable=True),
    sa.Column('to_status', STATUS, nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=False),
    sa.Column('admin_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['admin_id'], ['users.id'], name=op.f('fk_store_owner_status_changes_admin_id_users')),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], name=op.f('fk_store_owner_status_changes_owner_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_store_owner_status_changes'))
    )
    op.create_index(op.f('ix_store_owner_status_changes_owner_id'), 'store_owner_status_changes', ['owner_id'], unique=False)
    op.create_table('store_manager_assignments',
    sa.Column('manager_id', sa.Uuid(), nullable=False),
    sa.Column('store_id', sa.Uuid(), nullable=False),
    sa.Column('is_primary', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('assigned_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('assigned_by', sa.Uuid(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['assigned_by'], ['users.id'], name=op.f('fk_store_manager_assignments_assigned_by_users')),
    sa.ForeignKeyConstraint(['manager_id'], ['users.id'], name=op.f('fk_store_manager_assignments_manager_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['store_id'], ['restaurants.id'], name=op.f('fk_store_manager_assignments_store_id_restaurants'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_store_manager_assignments')),
    sa.UniqueConstraint('manager_id', 'store_id', name='uq_store_manager_assignments_manager_store')
    )
    op.create_index('ix_store_manager_assignments_store_id', 'store_manager_assignments', ['store_id'], unique=False)
    op.create_index('uq_store_manager_assignments_one_primary', 'store_manager_assignments', ['store_id'], unique=True, postgresql_where=sa.text('is_primary'))
    op.create_table('store_assignment_events',
    sa.Column('store_id', sa.Uuid(), nullable=False),
    sa.Column('manager_id', sa.Uuid(), nullable=False),
    sa.Column('action', ACTION, nullable=False),
    sa.Column('note', sa.String(length=300), server_default=sa.text("''"), nullable=False),
    sa.Column('admin_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['admin_id'], ['users.id'], name=op.f('fk_store_assignment_events_admin_id_users')),
    sa.ForeignKeyConstraint(['manager_id'], ['users.id'], name=op.f('fk_store_assignment_events_manager_id_users')),
    sa.ForeignKeyConstraint(['store_id'], ['restaurants.id'], name=op.f('fk_store_assignment_events_store_id_restaurants')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_store_assignment_events'))
    )
    op.create_index('ix_store_assignment_events_manager_time', 'store_assignment_events', ['manager_id', 'created_at'], unique=False)
    op.create_index('ix_store_assignment_events_store_time', 'store_assignment_events', ['store_id', 'created_at'], unique=False)

    # Backfill. Every store owner gets a profile (codes in sign-up order), and
    # every restaurant's owner becomes its primary manager. Admins who created
    # restaurants for testing get no profile: an admin isn't a store owner, so
    # those restaurants start with no manager and show up as "unassigned".
    op.execute("""
        INSERT INTO store_owner_profiles (user_id, owner_code, account_status)
        SELECT id, 'QSO-' || nextval('store_owner_code_seq'), 'ACTIVE'
        FROM (SELECT id FROM users WHERE role = 'STORE_OWNER' ORDER BY created_at, id) AS owners
    """)
    op.execute("""
        INSERT INTO store_owner_status_changes (id, owner_id, from_status, to_status, reason)
        SELECT gen_random_uuid(), user_id, NULL, 'ACTIVE', 'Existing restaurant owner when store management was introduced'
        FROM store_owner_profiles
    """)
    op.execute("""
        INSERT INTO store_manager_assignments (id, manager_id, store_id, is_primary, assigned_at)
        SELECT gen_random_uuid(), r.owner_id, r.id, true, r.created_at
        FROM restaurants r JOIN users u ON u.id = r.owner_id
        WHERE u.role = 'STORE_OWNER'
    """)
    op.execute("""
        INSERT INTO store_assignment_events (id, store_id, manager_id, action, note, created_at)
        SELECT gen_random_uuid(), store_id, manager_id, a.action::store_assignment_action,
               'Owner of the restaurant when store management was introduced', assigned_at
        FROM store_manager_assignments, (VALUES ('ASSIGNED'), ('PRIMARY_SET')) AS a(action)
    """)

    op.drop_index(op.f('ix_restaurants_owner_id'), table_name='restaurants')
    op.drop_constraint(op.f('fk_restaurants_owner_id_users'), 'restaurants', type_='foreignkey')
    op.drop_column('restaurants', 'owner_id')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('restaurants', sa.Column('owner_id', sa.UUID(), nullable=True))
    op.execute("""
        UPDATE restaurants r SET owner_id = a.manager_id
        FROM store_manager_assignments a WHERE a.store_id = r.id AND a.is_primary
    """)
    op.execute("""
        UPDATE restaurants r SET owner_id = (
            SELECT e.manager_id FROM store_assignment_events e
            WHERE e.store_id = r.id ORDER BY e.created_at DESC, e.id LIMIT 1
        ) WHERE r.owner_id IS NULL
    """)
    # Stores nobody ever managed (e.g. created by an admin): the first admin owns them.
    op.execute("""
        UPDATE restaurants SET owner_id = (SELECT id FROM users WHERE role = 'ADMIN' ORDER BY created_at LIMIT 1)
        WHERE owner_id IS NULL
    """)
    op.alter_column('restaurants', 'owner_id', nullable=False)
    op.create_foreign_key(op.f('fk_restaurants_owner_id_users'), 'restaurants', 'users', ['owner_id'], ['id'])
    op.create_index(op.f('ix_restaurants_owner_id'), 'restaurants', ['owner_id'], unique=False)

    op.drop_index('ix_store_assignment_events_store_time', table_name='store_assignment_events')
    op.drop_index('ix_store_assignment_events_manager_time', table_name='store_assignment_events')
    op.drop_table('store_assignment_events')
    op.drop_index('uq_store_manager_assignments_one_primary', table_name='store_manager_assignments', postgresql_where=sa.text('is_primary'))
    op.drop_index('ix_store_manager_assignments_store_id', table_name='store_manager_assignments')
    op.drop_table('store_manager_assignments')
    op.drop_index(op.f('ix_store_owner_status_changes_owner_id'), table_name='store_owner_status_changes')
    op.drop_table('store_owner_status_changes')
    op.drop_table('store_owner_profiles')
    op.drop_column('users', 'must_change_password')
    op.execute("DROP TYPE store_assignment_action")
    op.execute("DROP TYPE store_owner_account_status")
    op.execute("DROP SEQUENCE store_owner_code_seq")
    op.execute("ALTER TYPE user_role RENAME VALUE 'STORE_OWNER' TO 'RESTAURANT_OWNER'")
