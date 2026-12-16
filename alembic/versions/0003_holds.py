"""Order-level inventory holds, including expiry by a system actor."""

from alembic import op

revision = "0003_holds"
down_revision = "0002_constraints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 bootstraps from live metadata on fresh installs. Also upgrade real v1 DBs.
    op.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS reservation_status varchar(16)")
    op.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS reservation_expires_at timestamptz")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_orders_hold_due ON orders (reservation_expires_at) "
        "WHERE reservation_status = 'held'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_items_org_product ON order_items "
        "(organization_id, product_id)"
    )
    op.alter_column("audit_logs", "actor_id", nullable=True)


def downgrade() -> None:
    # Do not lose holds or attribute automated events to a real user on downgrade.
    op.execute("""
        DO $$ BEGIN
        IF EXISTS (SELECT FROM orders WHERE reservation_status = 'held')
           OR EXISTS (SELECT FROM audit_logs WHERE actor_id IS NULL) THEN
            RAISE EXCEPTION 'Release holds and archive system audit data before downgrading';
        END IF;
        END $$;
    """)
    op.alter_column("audit_logs", "actor_id", nullable=False)
    op.drop_index("ix_items_org_product", table_name="order_items")
    op.drop_index("ix_orders_hold_due", table_name="orders")
    op.drop_column("orders", "reservation_expires_at")
    op.drop_column("orders", "reservation_status")
