# Deployment

This API requires PostgreSQL 16 and a JWT secret of at least 32 characters. Docker Compose is the
supported local startup path. It runs migrations before starting Uvicorn and configures health
checks for the API and PostgreSQL services.

## 1. Prepare configuration

Copy the template and replace the values before exposing the service. Do not use the Compose
defaults outside a local development environment.

```bash
cp .env.example .env
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Set the generated value as `JWT_SECRET_KEY`, then set a strong `POSTGRES_PASSWORD`. When exposing
the API beyond local development, set `TRUSTED_HOSTS` to the actual host names and `CORS_ORIGINS`
to the browser origins that may call the API. Both values are JSON lists.

```dotenv
POSTGRES_PASSWORD=replace-with-a-unique-database-password
JWT_SECRET_KEY=replace-with-the-generated-secret
TRUSTED_HOSTS=["orders.example.com"]
CORS_ORIGINS=["https://console.example.com"]
```

## 2. Start and verify

```bash
docker compose up --build -d
docker compose ps
curl --fail --show-error http://localhost:8000/health
curl --fail --show-error http://localhost:8000/ready
```

`/health` reports whether the HTTP process is alive; `/ready` also verifies database access. The
OpenAPI interface is available at `http://localhost:8000/docs`.

## 3. Upgrade and rollback considerations

For an application upgrade, pull the intended revision and rebuild:

```bash
git pull --ff-only
docker compose up --build -d
docker compose logs --tail=100 api
```

Alembic applies forward migrations when the API container starts. Take and test a PostgreSQL backup
before deploying a revision containing a migration. A source-code rollback is safe only when the
new schema remains compatible; otherwise restore the database backup as well. Do not delete the
named `postgres_data` volume during a normal stop:

```bash
docker compose down
```

If local ports are already in use, choose different host ports without changing the container
configuration: `API_PORT=18000 POSTGRES_PORT=15432 docker compose up --build -d`. Use the API port
in the health checks and set `API_URL=http://localhost:18000` when running the demo scripts. The
database port is only needed by tools running on the host; the API uses the internal Compose network.

## 4. Operational checklist

- Terminate TLS at a reverse proxy and forward only the API port internally.
- Keep `.env` and database backups outside version control.
- Monitor container health and alert on failed `/ready` checks.
- Run `docker compose logs -f api` during rollout; logs are structured JSON and include request IDs.
- Back up PostgreSQL regularly and test a restore before relying on the backup plan.

## Order worker

The in-process worker is on by default. Apply all migrations before enabling
traffic. `WORKER_ENABLED=false` disables the automatic sweeps, not the logical
expiry of inventory holds. `WAREHOUSE_MOCK_FAILURES` defaults to 0; set a value
1–12 only for local failure testing. The [operations guide](OPERATIONS.md)
describes retries, replay limits and the local-only receiver. Back up the database
before any downgrade: 0004 and 0005 contain task and notification history.

## Hosted portfolio demo

Deploy the sandbox branch to a **separate, single-instance Docker service**. Give
it a dedicated PostgreSQL database and role that have no access to a real
database. Name the database e.g. `orders_demo`; do not reuse a personal or
production connection string. Only use fictional scenario data and test
credentials.

- Set `PUBLIC_DEMO=true`, `PUBLIC_DEMO_DATABASE=orders_demo`, and give
  `DATABASE_URL` a TLS PostgreSQL URL for that database (`postgresql+psycopg://`).
- Set independent values for `JWT_SECRET_KEY`, `JWT_ISSUER`, and
  `JWT_AUDIENCE`. Set `TRUSTED_HOSTS` to the service domain and include the
  same HTTPS origin in `CORS_ORIGINS`. Set `REFRESH_TOKEN_EXPIRE_DAYS=1`.
- Set `WORKER_ENABLED=true`. Set `WAREHOUSE_MOCK_FAILURES=1` to demonstrate a
  synthetic delivery failure and recovery. Do not configure real warehouse
  integrations.
- Use the root path to open the demo, and `/health` for the platform health
  probe. Check `/ready` once after deployment to validate database access.

The sandbox exposes only the writes needed by the demo, limits per-instance
writes and request size, and allows only synthetic signups. Its worker stops
querying idle databases, then resumes while visitors use the demo. Old
synthetic workspaces are removed after 24 hours on subsequent active worker
cycles. This is a bounded portfolio demonstration, not a production hosting
configuration. A free host can sleep; avoid an external keep-alive monitor.
