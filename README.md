# Order Management API

A multi-tenant modular monolith for customers, products, inventory, and order lifecycles built with FastAPI and PostgreSQL.

[![CI](https://github.com/JinyanShao/order-management-api/actions/workflows/ci.yml/badge.svg)](https://github.com/JinyanShao/order-management-api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

## Live Demo

[**Open the interactive order demo**](https://jinyanshao-order-demo.onrender.com/demo) (no account required).

Select **Race for the last unit** to watch two buyers compete for one item, then inspect the resulting shortage task and signed mock warehouse delivery. The hosted sandbox runs against its own PostgreSQL instance with synthetic data only; the free host may take about a minute to wake after idle time.

To try it locally, open `/demo` after starting the app. See the [operations guide](docs/OPERATIONS.md).

## Supported Scope

- Multi-tenant organizations with Bearer JWT authentication, rotating refresh tokens, and four roles (`owner`, `manager`, `staff`, `viewer`).
- Customers, products, stock adjustments, and draft orders with line-item pricing and PostgreSQL `int32` boundary validation.
- Optional time-limited draft inventory holds (`/reserve`, `/release`, `/availability`) with automatic expiry.
- Order lifecycle transitions:

```text
Create draft order → Confirm → Process → Ship
                     └──────────────────→ Cancel
```

- Operational exception desk (`insufficient_stock`, `stalled_order`) and tenant/order audit logs.
- Transactional `order.confirmed` outbox with signed local mock delivery, retry backoff, and bounded manual replay.

## Reliability Guarantees

- **Inventory locking**: Confirmation, reservation, cancellation, and stock adjustment lock the target order (when applicable) and then lock affected `products` rows in ascending product-ID order using `SELECT ... FOR UPDATE`. Competing confirmations or holds cannot oversell inventory or produce negative stock.
- **Transactional rollback**: Confirmation validates every line against stock minus other orders' live holds before mutating inventory, order state, outbox, or audit rows. Failed stock checks leave inventory and the order unchanged while recording an `insufficient_stock` exception and audit entry.
- **Optimistic locking**: Order mutations and transitions require an explicit `version`. Stale or concurrent conflicting writes return `409 OPTIMISTIC_LOCK_CONFLICT`, ensuring confirmed/processing stock is restored at most once on cancellation.
- **Strict PATCH validation**: `PATCH /api/v1/orders/{id}` preserves omitted fields, normalizes lowercase 3-letter currency codes to uppercase, and rejects explicit `null` for non-nullable `currency` or `customer_id` with `422 VALIDATION_ERROR` without mutating order, version, inventory, or audit state.
- **Idempotent order creation**: `POST /api/v1/orders` requires `Idempotency-Key`, scoped to `(organization_id, user_id, Idempotency-Key)` with a database unique constraint. Sequential or concurrent retries with the same key and normalized payload return the single created order; reusing a key with a different payload deterministically returns `409 IDEMPOTENCY_CONFLICT` even under concurrency. Different keys create distinct orders, and identical keys in different organizations are isolated.
- **Transactional outbox**: Order confirmation inserts a unique `order.confirmed` snapshot in the same transaction as stock deduction and audit logging. Each event records an immutable historical confirmation fact (not a mutable execution instruction), so subsequent order cancellation restores stock without suppressing or deleting pending, retrying, or failed `order.confirmed` deliveries.
- **Tenant isolation and boundaries**: Queries filter by the authenticated user's `organization_id` (cross-tenant IDs return `404 RESOURCE_NOT_FOUND`). Numeric inputs and derived totals are checked against PostgreSQL 32-bit `INTEGER` bounds (`422` for out-of-range inputs, `409` for state-dependent limits).

## Architecture

![Architecture diagram](docs/assets/architecture.svg)

```text
Router → Service → Repository → PostgreSQL
```

Routers parse requests and enforce auth/RBAC dependencies. Services enforce business rules and transaction boundaries. Repositories encapsulate tenant-scoped queries, pagination, and row locks.

More detail: [Architecture](docs/ARCHITECTURE.md).

## Order State Machine

![Order state machine](docs/assets/order-state-machine.svg)

- A `draft` without a live inventory hold may be updated, have items added/updated/removed, or be deleted.
- Only a non-empty `draft` can be confirmed; confirmation deducts stock once and enqueues `order.confirmed`.
- `confirmed → processing → shipped` is the fulfillment path.
- `draft`, `confirmed`, and `processing` can transition to `cancelled`; `shipped` cannot. Stock is restored only when cancelling from `confirmed` or `processing`.

## Authentication and Authorization

1. Register an organization and initial owner with `POST /api/v1/auth/register` (or sign in via `POST /api/v1/auth/login` with `organization_slug`, `email`, and `password`).
2. Send `Authorization: Bearer <access_token>` on protected `/api/v1/*` requests.
3. Rotate refresh tokens atomically with `POST /api/v1/auth/refresh` (row-locked so concurrent replay allows only one winner) and revoke them with `POST /api/v1/auth/logout`.

| Operation | Owner | Manager | Staff | Viewer |
|---|:---:|:---:|:---:|:---:|
| Manage users | Yes |  |  |  |
| Create, update, or deactivate products | Yes | Yes |  |  |
| Adjust stock | Yes | Yes |  |  |
| Create or update customers | Yes | Yes | Yes |  |
| Create, patch, reserve, release, or transition orders | Yes | Yes | Yes |  |
| Claim and resolve assigned exceptions | Yes | Yes | Yes |  |
| Dismiss active exceptions | Yes | Yes |  |  |
| Inspect and replay warehouse notifications | Yes | Yes |  |  |
| Delete draft orders or customers | Yes | Yes |  |  |
| View tenant data, availability, and audit logs | Yes | Yes | Yes | Yes |

Owner role/deactivation updates lock active owner rows and reject changes that would leave an organization without an active owner.

## API Overview

All business endpoints live under `/api/v1`; OpenAPI docs are served at `/docs` and document the shared `ErrorResponse` envelope across protected routes.

| Area | Operations |
|---|---|
| Authentication | Register, login, refresh, logout, current user (`/me`) |
| Users | List, create, retrieve, update, deactivate |
| Customers | List, create, retrieve, update, delete |
| Products | List, create, retrieve, update, deactivate, adjust stock, availability |
| Orders | List, create, retrieve, patch, delete draft, manage items |
| Transitions | Confirm, start processing, ship, cancel |
| Operations | Reserve, release, [exception queue](docs/OPERATIONS.md#exception-desk) |
| Notifications | [Transactional `order.confirmed` outbox, attempt history, and bounded replay](docs/OPERATIONS.md#signed-warehouse-notifications) |
| Audit | List tenant and order audit records |
| Health | `GET /health`, `GET /ready` |

List endpoints support bounded pagination (`page_size` 1–100), allowlisted sorting, search, status filters where applicable, and date filters. Every response includes `X-Request-ID`.

![Swagger UI preview](docs/assets/swagger-ui.svg)

## Run Locally

### Docker Compose (recommended)

Copy `.env.example` to `.env`, set a `JWT_SECRET_KEY` of at least 32 characters, and start PostgreSQL 16 + the API:

```bash
cp .env.example .env
docker compose up --build -d
curl --fail --show-error http://localhost:8000/ready
```

The API container runs `alembic upgrade head` before starting Uvicorn. Open `http://localhost:8000/docs` or `http://localhost:8000/demo` once `/ready` returns `{"status":"ready"}`. Override host ports with `API_PORT` and `POSTGRES_PORT` if needed.

### Key Environment Variables

See [`.env.example`](.env.example) and [Deployment](docs/DEPLOYMENT.md) for full details:

- `DATABASE_URL` — PostgreSQL connection string (`postgresql+psycopg://...`)
- `JWT_SECRET_KEY` — required signing key (minimum 32 characters)
- `CORS_ORIGINS`, `TRUSTED_HOSTS` — JSON string arrays for allowed browser origins and host headers
- `WORKER_ENABLED` — enables the 1-second in-process sweep worker (default `true`)
- `WAREHOUSE_MOCK_FAILURES` — optional local fault-injection count (`0`–`12`, default `0`) for mock delivery retries

## Example Request

After registering and creating a customer and product, create a draft order with an `Idempotency-Key`:

```bash
curl -X POST http://localhost:8000/api/v1/orders \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Idempotency-Key: order-2026-0001' \
  -H 'Content-Type: application/json' \
  -d '{
    "customer_id": "<customer-id>",
    "currency": "CHF",
    "items": [{"product_id": "<product-id>", "quantity": 2}]
  }'
```

Run `./scripts/verify-demo.sh` (see [Demo](docs/DEMO.md)) for the repeatable end-to-end flow covering registration, authentication, customer/product creation, idempotent order creation, confirmation, and stock verification.

## Testing

The test suite requires Python 3.12 (`>=3.12,<3.13`) and a disposable PostgreSQL 16 database whose name ends with `_test` (enforced by `tests/conftest.py`).

```bash
pip install -e '.[dev]'
export DATABASE_URL=postgresql+psycopg://orders:orders@localhost:5432/orders_test
export JWT_SECRET_KEY=test-secret-key-with-at-least-32-characters
ruff check src tests
ruff format --check src tests
alembic upgrade head
alembic check
pytest --cov=order_api --cov-fail-under=90
```

CI (`.github/workflows/ci.yml`) runs these exact lint, format, Alembic migration/schema-parity, and pytest coverage checks against PostgreSQL 16 (no static type-checker step is configured). The suite covers unit domain/security checks, API integration (auth, RBAC, tenant isolation, validation, pagination, audit logs, `int32` boundaries), Alembic empty-database and v1→v2 upgrade/downgrade verification, outbox delivery/retry/cancellation semantics, and multi-threaded PostgreSQL concurrency tests (confirmations, reservations, cancellations, idempotency races, and refresh-token rotation).

![Concurrent confirmation scenario](docs/assets/concurrency-test.svg)

Concurrency tests: [tests/integration/test_orders_extended.py](tests/integration/test_orders_extended.py) and [tests/integration/test_reservations.py](tests/integration/test_reservations.py).

## Repository Structure

```text
src/order_api/
├── api/           versioned routers, OpenAPI error schemas, auth/RBAC dependencies
├── core/          configuration, database engine/session, security, error handlers, logging
├── middleware/    request-ID propagation and structured request logging
├── models/        SQLAlchemy ORM models and constraints
├── repositories/  tenant-scoped queries, availability snapshots, and row locks
├── schemas/       Pydantic request/response validation and pagination models
├── services/      order, inventory, exception, outbox delivery, auth, and resource workflows
├── static/        built-in /demo HTML and client script
├── worker.py      in-process skip-locked maintenance worker
└── main.py        FastAPI application assembly and health endpoints
```

## Limitations

- Single-node Docker Compose setup (one API process, one PostgreSQL instance); not designed for high availability or multi-region deployment.
- The built-in `/demo` UI and maintenance worker run inside the API process; there is no external message broker, separate worker service, or external identity provider.
- Warehouse delivery uses an in-process signed `httpx.MockTransport` receiver, not a live third-party warehouse or exactly-once network protocol.
- Only `order.confirmed` outbox events are emitted; `order.cancelled` outbox events are not implemented in the current scope.
- Payment processing, shipping carrier integrations, multi-warehouse fulfillment, scheduled cleanup of expired refresh/idempotency records, keyset pagination, and reverse-proxy body limits are out of scope.

## Documentation

- [Architecture](docs/ARCHITECTURE.md) — module boundaries, locking order, and transaction model.
- [Operations](docs/OPERATIONS.md) — inventory holds, exception desk, and signed outbox notifications.
- [Demo](docs/DEMO.md) — repeatable `curl`/`jq` acceptance script.
- [Deployment](docs/DEPLOYMENT.md) — configuration, Compose operation, and upgrade checklist.
- [V2 design notes](docs/v2-design.md) — future engineering directions.
- [Contributing](CONTRIBUTING.md) — commit conventions.

## License

Released under the [MIT License](LICENSE).
