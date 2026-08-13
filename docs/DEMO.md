# Reproducible demo

The demo creates an isolated organization, customer, product, and draft order, then confirms the
order. Confirmation deducts inventory in one transaction. Each run uses a timestamped organization
slug, so it can be run repeatedly. The script waits up to 30 seconds for the API health check.

## Prerequisites

- Docker Compose stack started with the commands in [DEPLOYMENT.md](DEPLOYMENT.md)
- `curl` and `jq` installed locally

## Run

```bash
./scripts/demo.sh
```

Expected output has this shape (IDs and organization slug change on each run):

```json
{
  "order_status": "confirmed",
  "order_total_cents": 5000,
  "remaining_stock": 10
}
```

For a machine-checkable acceptance run, use:

```bash
./scripts/verify-demo.sh
```

The command exits non-zero unless the service is healthy, the order is confirmed, the server-side
total is CHF 50.00 (5000 cents), and stock falls from 12 to 10. It exercises registration,
authentication, customer and product creation, idempotent order creation, and transactional stock
deduction.

## API screenshot

After the stack is running, open `http://localhost:8000/docs` to use the generated Swagger UI.
The following captured response is the expected visible result of the demo flow:

![Demo verification response](assets/demo-verification.svg)
