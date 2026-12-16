# V2 Design Notes

Implemented work is linked to its contract. Other items are future directions.

## Operations Workflow

- [Implemented: staff exception desk, assignment and audit](OPERATIONS.md#exception-desk).
- [Implemented: time-limited inventory reservations](OPERATIONS.md).
- Scheduled cleanup for expired refresh-token and idempotency records.

## Integration and Automation

- [Implemented: in-process database worker](OPERATIONS.md).
- [Implemented: transactional outbox and signed mock deliveries](OPERATIONS.md#signed-warehouse-notifications).
- Bounded, administrator-managed rules for predefined order conditions.

## Scale and Operations

- Keyset pagination for high-volume queries.
- Application and reverse-proxy request-body limits.
- OpenTelemetry tracing when deployment topology requires it.
- Availability, backup, and recovery patterns beyond the local Compose setup.
