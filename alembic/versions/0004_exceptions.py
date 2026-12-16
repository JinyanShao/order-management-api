"""Operational exceptions and ownership."""

from alembic import op

revision = "0004_exceptions"
down_revision = "0003_holds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The initial migration also creates mapped tables on fresh installations.
    op.execute("""
        CREATE TABLE IF NOT EXISTS order_exceptions (
            id uuid PRIMARY KEY,
            organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            order_id uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            order_version integer NOT NULL,
            severity varchar(12) NOT NULL,
            kind varchar(32) NOT NULL,
            details json NOT NULL,
            status varchar(16) NOT NULL,
            assigned_to uuid REFERENCES users(id) ON DELETE RESTRICT,
            resolution varchar(500),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_exception_status
                CHECK (status IN ('open','acknowledged','resolved','dismissed')),
            CONSTRAINT ck_exception_severity CHECK (severity IN ('normal','high'))
        );
        CREATE INDEX IF NOT EXISTS ix_exception_queue
            ON order_exceptions (organization_id, status, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_live_exception
            ON order_exceptions (organization_id, order_id, kind)
            WHERE status IN ('open','acknowledged');
        CREATE INDEX IF NOT EXISTS ix_exception_version
            ON order_exceptions (order_id, kind, order_version);
        CREATE INDEX IF NOT EXISTS ix_orders_stalled ON orders (status, updated_at);
    """)


def downgrade() -> None:
    op.drop_index("ix_orders_stalled", table_name="orders")
    op.drop_table("order_exceptions")
