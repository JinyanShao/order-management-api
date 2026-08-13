# Roadmap

This document records possible future work. None of the items below are part of the current API unless they are implemented and documented in the main [README](../README.md).

## Operations workflow

- Order exceptions with assignment, acknowledgement, resolution, and audit history.
- Time-limited inventory reservations before order confirmation.
- Scheduled cleanup of expired refresh-token and idempotency records.

## Integration and automation

- Background processing for time-driven work.
- Transactional outbox records and signed webhook delivery with retry tracking.
- Bounded, administrator-managed automation rules for predefined order conditions.

## Scale and operations

- Keyset pagination for high-volume queries.
- Application and reverse-proxy request-body limits.
- OpenTelemetry tracing where deployment topology requires it.
- Deployment patterns for availability, backups, and recovery beyond the local Compose setup.
