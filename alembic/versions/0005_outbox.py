"""Transactional order outbox, append-only attempt history and local receipts."""

from alembic import op

revision = "0005_outbox"
down_revision = "0004_exceptions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS order_deliveries (
            id uuid PRIMARY KEY,
            organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            order_id uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            event_type varchar(48) NOT NULL,
            payload json NOT NULL,
            status varchar(16) NOT NULL,
            attempt_count integer NOT NULL,
            cycle_attempts integer NOT NULL,
            replay_count integer NOT NULL,
            next_attempt_at timestamptz,
            delivered_at timestamptz,
            last_error varchar(120),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (organization_id, order_id, event_type),
            CONSTRAINT ck_delivery_status CHECK (status IN ('pending','delivered','failed')),
            CONSTRAINT ck_delivery_budget
                CHECK (replay_count BETWEEN 0 AND 2 AND attempt_count BETWEEN 0 AND 12)
        );
        CREATE INDEX IF NOT EXISTS ix_delivery_queue
            ON order_deliveries (organization_id, status, created_at);
        CREATE INDEX IF NOT EXISTS ix_delivery_due
            ON order_deliveries (next_attempt_at) WHERE status = 'pending';
        CREATE TABLE IF NOT EXISTS delivery_attempts (
            id uuid PRIMARY KEY,
            delivery_id uuid NOT NULL REFERENCES order_deliveries(id) ON DELETE CASCADE,
            number integer NOT NULL,
            replay_count integer NOT NULL,
            status_code integer,
            error varchar(120),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (delivery_id, number)
        );
        CREATE TABLE IF NOT EXISTS mock_receipts (
            event_id uuid PRIMARY KEY REFERENCES order_deliveries(id) ON DELETE CASCADE,
            received_at timestamptz NOT NULL DEFAULT now()
        );
    """)


def downgrade() -> None:
    op.drop_table("mock_receipts")
    op.drop_table("delivery_attempts")
    op.drop_table("order_deliveries")
