# Order Management API

A multi-tenant API for managing customers, products, inventory, and order lifecycles with PostgreSQL-backed consistency controls.

[![CI](https://github.com/JinyanShao/order-management-api/actions/workflows/ci.yml/badge.svg)](https://github.com/JinyanShao/order-management-api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

## Overview

The service exposes a versioned REST API for organization-scoped users, customers, products, stock, orders, and audit records. It is built with FastAPI, SQLAlchemy, Alembic, and PostgreSQL.

Order confirmation is treated as a business transaction rather than a field update: it validates the order state and version, locks the affected product rows, validates stock, deducts inventory, records an audit event, and commits the result together.

## Engineering Highlights

- Organization-scoped queries and role-based authorization for owner, manager, staff, and viewer roles.
- Explicit order-state transitions with server-calculated monetary totals in integer cents.
- PostgreSQL `SELECT ... FOR UPDATE` locks for inventory-sensitive confirmations, cancellations, and stock adjustments.
- Optimistic concurrency control for order mutations through an explicit `version` field.
- Idempotent order creation scoped to the authenticated user and organization.
- Audit records for order creation, order changes and transitions, and stock adjustments.
- PostgreSQL-backed integration and concurrency tests, with a 90% coverage gate in CI.

## Architecture

![Architecture diagram](docs/assets/architecture.svg)

HTTP routers handle request parsing and dependency injection. Services enforce authorization-sensitive business rules and own transaction commits. Repositories provide organization-scoped persistence operations and row-locking queries. PostgreSQL is the system of record.

See [Architecture](docs/ARCHITECTURE.md) for layer responsibilities and transaction boundaries.

## Order Lifecycle

![Order state machine](docs/assets/order-state-machine.svg)

```text
draft ──► confirmed ──► processing ──► shipped
  │           │              │
  └───────────┴──────────────┴──────► cancelled
```

- Draft orders can be updated, have items changed, or be deleted.
- Only a non-empty draft can be confirmed.
- Confirmed orders can move to `processing`; processing orders can move to `shipped`.
- Draft, confirmed, and processing orders can be cancelled. Cancellation restores stock only when the prior state was confirmed or processing.
- Shipped orders cannot be cancelled.

All order updates and transitions require the caller's current `version`. A stale version returns `OPTIMISTIC_LOCK_CONFLICT`.

## Transactions and Concurrency

The order service locks the order row before validating a transition. When confirmation or cancellation changes inventory, it also locks the associated product rows in ascending product-ID order.

```text
Confirm draft order
    |
    v
Lock order row and validate state/version
    |
    v
Lock affected product rows
    |
    v
Validate available stock
    |
    v
Deduct stock, update order state/version, write audit record
    |
    v
Commit transaction
```

If stock validation fails, the transaction is not committed and no stock is deducted. The integration suite runs two confirmations concurrently against limited stock and verifies that exactly one succeeds and inventory never becomes negative.

## Idempotency

`POST /api/v1/orders` requires an `Idempotency-Key` header. The service stores the key with a SHA-256 hash of the request payload and scopes the record to the current organization and user.

- Repeating the same request with the same key returns the original order.
- Reusing a key with a different payload returns `IDEMPOTENCY_CONFLICT`.
- A uniqueness constraint also handles concurrent attempts to create the same scoped key.

## Multi-Tenancy and Authorization

The authenticated access token resolves to an active user and its `organization_id`. Resource repositories filter reads and lists by that organization; direct lookups return `RESOURCE_NOT_FOUND` when an object belongs to another organization. Role checks then restrict allowed operations.

| Operation | Owner | Manager | Staff | Viewer |
|---|:---:|:---:|:---:|:---:|
| Manage users | ✓ |  |  |  |
| Create, update, or deactivate products | ✓ | ✓ |  |  |
| Adjust stock | ✓ | ✓ |  |  |
| Create or update customers | ✓ | ✓ | ✓ |  |
| Create or modify orders | ✓ | ✓ | ✓ |  |
| Delete draft orders | ✓ | ✓ |  |  |
| View tenant-scoped data and audit logs | ✓ | ✓ | ✓ | ✓ |

When a user role or active status change could remove ownership, the service locks the active owner rows and rejects any change that would leave an organization without an active owner.

## API Overview

All business endpoints are under `/api/v1`; the generated OpenAPI UI is available at `/docs`.

| Area | Operations |
|---|---|
| Health | `GET /health`, `GET /ready` |
| Authentication | Register, login, refresh, logout, current user |
| Users | List, create, retrieve, update, deactivate |
| Customers | List, create, retrieve, update, delete |
| Products | List, create, retrieve, update, deactivate, adjust stock |
| Orders | List, create, retrieve, update, delete draft, manage items |
| Order transitions | Confirm, start processing, ship, cancel |
| Audit | List tenant audit records and order audit records |

List endpoints use bounded pagination (`page_size` up to 100), supported sort fields, optional search, and date filters. Application errors use a consistent JSON envelope and responses include `X-Request-ID`.

![Swagger UI preview](docs/assets/swagger-ui.svg)

## Getting Started

### Prerequisites

- Docker with Docker Compose
- A `.env` file with a `JWT_SECRET_KEY` of at least 32 characters

### Run locally

```bash
cp .env.example .env
docker compose up --build -d
```

The API applies Alembic migrations before Uvicorn starts. Check readiness and open the OpenAPI UI:

```bash
curl --fail --show-error http://localhost:8000/ready
open http://localhost:8000/docs
```

Use `API_PORT` and `POSTGRES_PORT` to change host ports when necessary. See [Deployment](docs/DEPLOYMENT.md) for configuration, upgrade, and operational guidance.

## Testing

CI runs Ruff checks, applies and validates Alembic migrations against PostgreSQL 16, then runs the test suite with a 90% coverage threshold.

The tests cover:

- password hashing, JWT issuer/audience validation, and token type/expiry checks;
- registration rollback, refresh-token rotation, logout, and concurrent refresh-token use;
- authentication, RBAC, tenant isolation, pagination, filtering, and API error responses;
- order state guards, totals, draft-only edits, audit records, idempotency, and optimistic locking;
- transaction rollback for insufficient stock; and
- concurrent confirmation with constrained inventory.

Run the suite against a PostgreSQL database whose name ends in `_test`:

```bash
export DATABASE_URL=postgresql+psycopg://orders:orders@localhost:5432/orders_test
export JWT_SECRET_KEY=test-secret-key-with-at-least-32-characters
pytest --cov=order_api --cov-fail-under=90
ruff check src tests
ruff format --check src tests
```

![Concurrent inventory test result](docs/assets/concurrency-test.svg)

## Security

- Passwords are stored with Argon2 hashes.
- Access tokens are signed JWTs with expiry, issuer, audience, type, subject, and `jti` claims.
- Refresh tokens are random opaque values; only SHA-256 digests are persisted, and a token is revoked when it is refreshed.
- Authentication responses do not disclose whether a user or organization exists.
- CORS and trusted-host policies are configured through environment variables.
- Structured request logs omit request bodies, passwords, and tokens.

## Limitations

- The Compose setup runs one API process and one PostgreSQL instance; it does not provide multi-region deployment or high availability.
- There is no frontend, background worker, message broker, webhook delivery, or external identity-provider integration.
- Inventory is deducted at confirmation; expiring inventory reservations are not implemented.
- Expired refresh tokens and idempotency records are not removed by a scheduled cleanup task.
- Pagination uses offsets and is not optimized for very large result sets.
- Application-level request-body size limits are not configured.

## Documentation

- [Architecture](docs/ARCHITECTURE.md) — current layers, request path, and transaction boundaries.
- [Demo](docs/DEMO.md) — repeatable API workflow and expected result.
- [Deployment](docs/DEPLOYMENT.md) — configuration, Compose operation, upgrades, and rollback considerations.
- [Roadmap](docs/ROADMAP.md) — possible future work that is not part of the current API.
- [Contributing](CONTRIBUTING.md) — local checks and contribution conventions.

## License

Released under the [MIT License](LICENSE).
