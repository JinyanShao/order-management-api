# Architecture

## Current system

The application is a single FastAPI process backed by PostgreSQL. Docker Compose runs two services: `api` and `postgres`.

```text
HTTP request
    |
    v
FastAPI router
    |  request parsing, response models, dependencies
    v
Service
    |  business rules, state validation, commits
    v
Repository
    |  organization-scoped queries, pagination, row locks
    v
PostgreSQL
```

`src/order_api/api` contains versioned routers and authentication/role dependencies. `src/order_api/services` contains authentication, resource, and order-domain operations. `src/order_api/repositories` contains reusable tenant-scoped queries and locking functions. Models, schemas, configuration, database setup, error handling, and request logging are kept in their corresponding packages under `src/order_api`.

## Request identity and tenant boundary

Bearer-token authentication decodes an access token, loads the active user, and places the user and organization identifiers in the request context. Router dependencies apply role checks. Resource repositories add `organization_id` predicates to reads and lists, while order-specific lookups and product locks include the same tenant predicate.

An object from another organization is treated as not found. Authorization does not replace query scoping: both controls are applied.

## Transaction boundaries

Services commit after a complete business operation. For example, order confirmation changes product inventory, order state, order version, and audit data before calling `commit()` once. If validation raises an error before the commit, the session context does not persist those changes.

The same approach is used for cancellation with stock restoration, stock adjustments, order edits, registration with its initial refresh token, and refresh-token rotation.

## Inventory-sensitive operations

The order service first locks the target order with `FOR UPDATE`. Confirmation and cancellation then lock all affected products with `FOR UPDATE`, ordered by product ID. This keeps stock validation and the resulting deduction or restoration in the same database transaction.

Stock adjustment uses the same product-locking helper. The database also enforces non-negative product stock with a check constraint.

## Persistence and schema changes

SQLAlchemy models define tables, relationships, database constraints, indexes, and explicit foreign-key deletion behavior. Alembic migrations are the source of schema changes. The API container applies `alembic upgrade head` before starting Uvicorn.

See [Deployment](DEPLOYMENT.md) for the Compose startup path and upgrade guidance.
