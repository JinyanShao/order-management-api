# Order operations

All application paths below are relative to `/api/v1`. Apply `alembic upgrade head`
before starting Uvicorn. The API's lifespan starts an in-process poller (one-second
interval). Multiple instances may share a database. With `WORKER_ENABLED=false`,
run `python -c 'from order_api.worker import run_cycle; run_cycle()'` on a schedule
instead. System audit entries have a null actor; they never impersonate a user.

## Hold the last item

Open `/demo` → **Race for the last unit**. Two distinct customers in one new tenant
send concurrent reservation requests. Either can win. PostgreSQL, not a browser
timer, determines when the losing customer can confirm. Each run persists demo data;
use an isolated database.

* Writers: `POST /orders/{id}/reserve` with `{"version":1,"ttl_seconds":8}`.
  The TTL defaults to 900 seconds, bounded to 5–1800. One whole, nonempty draft
  at a time; no extensions, partial holds or edits during a live hold.
* `GET /products/{id}/availability` (all tenant roles) reports stock on hand,
  reserved units, available units and the database timestamp in **one snapshot**.
  Product stock changes only at confirmation. Negative adjustments and direct
  unreserved confirmations cannot consume another draft's hold.
* `POST /orders/{id}/confirm`, `/release` or `/cancel` with the returned version.
  Conversion deducts once. Release or draft cancellation does not credit physical
  stock. Cancellation after confirmation restores it as in v1.
* At the exclusive deadline, availability immediately ignores the hold, even with
  the worker paused. A sweep locks at most 100 due orders via SKIP LOCKED, marks
  each expired, increments its version and audits once. A stale version returns
  409; reload and re-reserve an expired order before confirmation. An expired hold
  discovered by an edit is recorded in that edit's transaction.
* Writers lock the draft, then product rows in UUID order, then read live holds
  using a new statement timestamp. The original unreserved v1 flow remains valid.
  Before rolling back the hold schema, release active holds and preserve system
  audit records; migration 0003 refuses a lossy downgrade in these cases.

## Exception desk

Use the **Order exceptions** panel on `/demo`. A race opens one real shortage
task in that demo tenant. Claim it, inspect order history and enter a closing
note. The desk can also use an existing employee account (localhost/HTTPS).
The selected tenant is named above the queue. Credentials are not saved in
browser storage. Running a demo never writes into a signed-in organization.

* A shortage on a reserve or confirm records an exception and audit before
  returning the original 409. **Only the exception and audit are committed**:
  no change to the order, version, items, reservation or stock. Repeated attempts
  share one live task per order and reason. Details describe the first occurrence;
  recovery does not erase the need for a human disposition.
* The poller detects confirmed/processing orders idle for 24 hours. Dismissing
  or resolving suppresses repeat detection at the same order version. Deleting
  a draft cascades its queue records but preserves tenant audit history.
* Staff, managers and owners: `GET /exceptions?status=open&page=1&page_size=20`
  (search kind/severity); `POST /exceptions/{id}/claim` assigns to self and changes
  open → acknowledged. Only that assignee can `POST /exceptions/{id}/resolve`.
  Managers and owners may instead `POST /exceptions/{id}/dismiss` on any active
  task. Both closures require `{"reason":"..."}` (1–500 trimmed
  characters). Terminal states do not reopen. An invalid transition yields 409,
  wrong role or assignee 403, unknown or other-tenant task 404.
* The order audit records actor, time, task ID and transition. As with other
  order audits, tenant viewers can see the history but cannot open the desk or
  change tasks. Do not include sensitive details in closing notes.

## Signed warehouse notifications

Confirmation writes a unique `order.confirmed` snapshot to PostgreSQL in the
**same transaction** as the order, stock and audit. A rollback leaves no event.
The snapshot includes event, organization and order IDs, occurrence time, version,
currency, total and item IDs/quantities. There is no customer email or credential.
Each event records an immutable historical confirmation fact, not a mutable
execution instruction: cancelling the order later restores physical stock and
audits the cancellation without suppressing or deleting a pending, retrying, or
failed `order.confirmed` delivery. (`order.cancelled` outbox events are not
emitted in the current scope.)

A worker claims one due row in `(next_attempt_at, id)` order with
`FOR UPDATE SKIP LOCKED`, processes at most 20 per tick and commits each attempt
independently. This intentionally uses
**HTTPX MockTransport only**: no DNS, sockets, redirects, external warehouse,
caller-supplied URL or separate service. The local receiver verifies the HMAC-SHA256
of `timestamp + "." + raw JSON bytes` (five-minute skew), matches the signed event ID
against `Idempotency-Key` and records at most one receipt for that ID. Its ephemeral
signing key is local to the process and independent of the JWT key. No signatures
or secrets are stored in the attempt history.

* 2xx → delivered. Transport errors, 408, 429 and 5xx → retry after 2, 4, 8 seconds
  (plus polling latency), then failed. Other responses fail immediately.
  The original attempt counts as one of four. History and the event ID survive
  replay; at most two manual replays, hence at most 12 total attempts.
* Managers/owners: `GET /deliveries?status=failed` returns a paged queue with all
  attempts, timestamps, sanitized failures and the next due time. The desk shows
  the same history and refreshes pending results for about 30 seconds.
  `POST /deliveries/{id}/replay` with the last observed `{"replay_count":0}`
  requeues a failed notification and audits the actor. Repeated/stale, delivered
  and exhausted replay requests return 409. There is no send-to-URL option.
* Try locally: set `WAREHOUSE_MOCK_FAILURES=1` before starting the API to see a
  temporary 503 and automatic recovery, or `4` to exhaust the first cycle. Run
  the race at `/demo`, wait about 20 seconds after confirmation, then select
  **Replay notification** for a successful fifth attempt. Defaults to zero; this
  local fault-injection setting applies to **every** event in the instance.
  Restore zero for normal operation.

Local receipts and attempt history share one transaction. This is a simulation,
not a claim of exactly-once network delivery. A real receiver would need durable
idempotency, separately provisioned signing secrets, restricted endpoints, timeouts
and a crash-safe delivery lease before replacing this short local transaction.
