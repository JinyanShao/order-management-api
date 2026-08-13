# V2 Design Notes

The items in this document are design directions only. They are not implemented in the current API and do not change its documented behavior.

## Operations Workflow

- Order exceptions with assignment, acknowledgement, resolution, and audit history.
- Time-limited inventory reservations before confirmation.
- Scheduled cleanup for expired refresh-token and idempotency records.

## Integration and Automation

- Background processing for time-driven work.
- Transactional outbox records and signed webhook delivery with retry tracking.
- Bounded, administrator-managed rules for predefined order conditions.

## Scale and Operations

- Keyset pagination for high-volume queries.
- Application and reverse-proxy request-body limits.
- OpenTelemetry tracing when deployment topology requires it.
- Availability, backup, and recovery patterns beyond the local Compose setup.
