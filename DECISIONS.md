# Engineering & Architecture Decisions

> **[REVIEW NOTE FOR AUTHOR]:** Before submitting, please review the trade-offs, the *Decision I am least confident about* section, and the *What I would do with one more week* priorities to confirm they accurately reflect your own engineering judgment.

## What I Built

I built a minimal non-streaming LLM gateway in Python 3.12 and FastAPI that sits between client applications and Google's Gemini Developer API. Callers authenticate with gateway-issued `gw_...` virtual API keys whose SHA-256 hashes and lifetime request budgets live in PostgreSQL, completely isolating the server-side `GEMINI_API_KEY`. Every admitted request atomically reserves one budget unit in PostgreSQL before calling Gemini, enforces bounded retries and strict timeouts, and persists token counts and estimated costs in `usage_logs`.

## Moving Parts & Request Lifecycle

```text
Client
  |  POST /v1/chat/completions  (Authorization: Bearer gw_...)
  v
1. Request ID Middleware (app/main.py)
  |  Generates server-side req_<uuid4> and attaches X-Request-ID
  v
2. Pydantic Validation + Policy Checks (app/schemas.py, app/services/gateway.py)
  |  Rejects invalid roles, blank content, stream=True, unsupported fields,
  |  disallowed models, max_tokens > MAX_OUTPUT_TOKENS, or chars > MAX_INPUT_CHARACTERS (422)
  v
3. Virtual Key Auth (app/dependencies.py, app/security.py)
  |  SHA-256 hashes Bearer token -> indexed lookup on virtual_keys.key_hash
  |  Rejects missing/unknown/revoked keys (401)
  v
4. Atomic Budget Reservation [TX 1: OPEN -> UPDATE -> INSERT -> COMMIT -> CLOSE] (app/services/budget.py)
  |  UPDATE virtual_keys SET requests_used = requests_used + 1
  |   WHERE id = :key_id AND is_active = TRUE AND requests_used < request_budget
  |   RETURNING requests_used, request_budget;
  |  Inserts usage_logs(status='pending') in the SAME transaction, then COMMITS.
  |  If 0 rows updated -> 401 (revoked concurrently) or 429 budget_exhausted (never hits Gemini).
  v
5. Gemini Provider Adapter + Bounded Retries (app/services/gateway.py, app/providers/gemini.py)
  |  Acquires asyncio.Semaphore(PROVIDER_MAX_CONCURRENCY) within request deadline
  |  Calls google-genai client.aio.models.generate_content (SDK retries disabled: attempts=1)
  |  Retries at most PROVIDER_MAX_RETRIES=1 on transient 5xx/network errors with jittered backoff
  |  Fails fast on 429 quota exhaustion (503) and 401/403 auth errors (502)
  v
6. Usage Persistence [TX 2: OPEN -> UPDATE -> COMMIT -> CLOSE] (app/services/usage.py)
  |  Computes free-tier ($0) and paid-tier equivalent cost (app/services/pricing.py)
  |  Updates usage_logs with status ('success' or 'failed'), tokens, latency, attempts, error_code
  v
7. JSON Response (or sanitized GatewayError envelope)
```

Each component has one responsibility: `app/routes/` handles HTTP extraction and status codes; `app/dependencies.py` enforces authentication; `app/services/budget.py`, `keys.py`, `usage.py`, and `pricing.py` own PostgreSQL invariants and cost math; `app/providers/gemini.py` isolates SDK types and exception mapping; and `app/config.py` validates startup environment invariants.

## Most Important Engineering Decisions

### 1. FastAPI + Sync SQLAlchemy + Async Provider Calls (Over Django/DRF or Full Async SQLAlchemy)
- **Options considered:** Django + DRF, Flask + Gunicorn, or FastAPI + async SQLAlchemy (`psycopg` async + greenlet).
- **Choice:** FastAPI with synchronous SQLAlchemy 2.x (run via `run_in_threadpool` in async chat routes) paired with `google-genai`'s native async `client.aio.models.generate_content`.
- **Trade-off accepted:** Short DB transactions pay a tiny threadpool dispatch overhead (~sub-millisecond) instead of pure async DB sockets. In exchange, Alembic migrations, SQLAlchemy session management, and multi-threaded PostgreSQL tests stay simple and reliable without greenlet/event-loop coupling.
- **When to change:** Under thousands of DB queries per second, migrating to async SQLAlchemy (`AsyncSession`) removes threadpool hops.

### 2. PostgreSQL for Both Key State and Concurrency Control (Over SQLite or Adding Redis)
- **Options considered:** SQLite for simplicity, or PostgreSQL + Redis for atomic rate/budget counters.
- **Choice:** Single PostgreSQL 16 database using row-level conditional `UPDATE`s and `CHECK` constraints, plus an in-process `asyncio.Semaphore` to cap concurrent upstream calls.
- **Trade-off accepted:** Every completion request performs two brief database round trips (reserve + finalize), adding a few milliseconds of latency on remote DBs (e.g., Neon). In exchange, there is zero Redis state drift, no split-brain between cache counters and durable logs, and full ACID guarantees on `requests_used <= request_budget`.
- **When to change:** When single-key throughput reaches thousands of QPS or multi-region low-latency edge enforcement is needed, introduce Redis Lua/atomic pre-checks synced with async PostgreSQL settlement.

### 3. Lifetime Request-Count Budgets (Over Token or USD Budgets)
- **Options considered:** Monetary USD cap, pre-estimated token cap, or lifetime request count cap.
- **Choice:** Integer `request_budget` per key, enforced before calling Gemini, while still logging exact input/output/thinking tokens and estimated equivalent paid-tier USD cost per request.
- **Trade-off accepted:** A caller making 10 tiny 20-token prompts consumes the same budget as 10 prompts hitting `MAX_OUTPUT_TOKENS` (512). However, request counts match how Gemini's Free Tier enforces quotas (RPM and RPD), avoid inaccurate pre-flight tokenizer estimation or complex post-call token overage clawbacks, and remain 100% deterministic under concurrency.
- **When to change:** Once billing moves to paid token tiers, reserve an upper-bound token/USD hold (`max_input + max_output_tokens`) upfront and settle the exact delta after the response.

### 4. Non-Streaming `generateContent` Only (Over SSE Streaming or Stateful Interactions)
- **Options considered:** Server-Sent Events (`stream=True`), or the Gemini Interactions API with server-side `previous_interaction_id`.
- **Choice:** Non-streaming stateless `generate_content`, returning a single JSON payload after persisting final usage.
- **Trade-off accepted:** Higher time-to-first-byte for long answers (`stream=True` is explicitly rejected with `422`). In exchange, Gemini delivers complete `usage_metadata` in one object, DB persistence completes synchronously before returning `200`, and mid-stream disconnects do not create partial-output accounting edge cases.
- **When to change:** When interactive chat UX requires low time-to-first-token, stream SSE chunks and finalize usage persistence inside a `finally` stream wrapper (acknowledging client-disconnect risk).

### 5. Synchronous Durable Logging + Disabled SDK Retries (Over Background Queues & Default SDK Retries)
- **Options considered:** Fire-and-forget FastAPI `BackgroundTasks` for usage logging, and leaving `google-genai`'s default HTTP retry settings enabled.
- **Choice:** Synchronous `usage_logs` finalization before returning HTTP `200` (returning `503 usage_persistence_failed` if the DB write fails after Gemini succeeds), and explicitly passing `HttpRetryOptions(attempts=1)` to `google-genai` so the gateway owns all retry decisions.
- **Trade-off accepted:** Client latency includes the final DB `UPDATE` commit, and a DB blip after Gemini responds turns a completed generation into a `503`. The upside is strict accounting integrity—we never tell a caller `200 OK` if their usage wasn't durably recorded—and zero hidden retry multiplication (by inspection, `google-genai 3.9.0` otherwise defaults to 5 attempts including `429`).
- **When to change:** At high scale where write latency matters more than strict per-request durability, emit usage events to a durable log/queue (Kafka/SQS) with idempotent consumers.

## First-Principles Question: Why Enforce Budgets at the Gateway?

Callers cannot enforce their own budgets for three structural reasons:
1. **Shared credentials & blast radius:** Clients cannot be given the upstream `GEMINI_API_KEY`—even an honest client could leak it, and a compromised client could drain the entire Google Cloud project quota across all tenants.
2. **Distributed concurrency:** Even well-intentioned callers running multiple workers or browser tabs cannot coordinate a shared budget locally without hitting race conditions. Only a central gatekeeper behind a single source of truth can serialize reservations across independent callers.
3. **Accidental loops & prompt bugs:** Most real-world budget blowups come from retry bugs or runaway scripts in client code, not malice. Central enforcement at the gateway guarantees a hard stop (`429 budget_exhausted`) that physically blocks traffic before it touches the upstream provider.

## Concurrency

Suppose a virtual key has `request_budget = 3` and `requests_used = 2` (1 remaining), and 2 (or 10) concurrent requests arrive simultaneously:

- **Why `SELECT` then `UPDATE` fails:** If two requests both execute `SELECT requests_used, request_budget FROM virtual_keys WHERE id = :id`, both read `2 < 3`, both pass validation, both call Gemini, and both run `UPDATE ... SET requests_used = requests_used + 1` -> `requests_used` becomes `4` (`> 3`), overspending the budget and sending 2 upstream calls.
- **How our implementation prevents overspending:** Every admitted request runs a single atomic PostgreSQL statement (`app/services/budget.py`):
  ```sql
  UPDATE virtual_keys
  SET requests_used = requests_used + 1, updated_at = :now
  WHERE id = :key_id AND is_active = TRUE AND requests_used < request_budget
  RETURNING requests_used, request_budget;
  ```
  PostgreSQL acquires a row-level exclusive lock on that `virtual_keys` row, increments `requests_used` for the winning transaction (`2 -> 3`), and commits together with the `pending` `usage_logs` row. The losing concurrent transaction blocks briefly on the row lock, re-evaluates the `WHERE` predicate against the newly committed `requests_used = 3`, matches `0` rows (`3 < 3` is false), and returns `429 budget_exhausted` without ever calling Gemini. A database-level `CHECK (requests_used <= request_budget)` backs this up as a hard invariant.
- **Transaction boundary:** Notice that `TX 1` commits and closes its DB session *before* the gateway invokes `provider.generate(...)`. We never hold a PostgreSQL connection or row lock across a 1–20s external LLM network call, which would otherwise exhaust the DB connection pool under moderate concurrency.
- **Concurrent admin updates:** `PATCH /admin/keys/{key_id}` (`app/services/keys.py`) uses the same conditional pattern (`WHERE id = :key_id AND requests_used <= :new_budget`), preventing an admin reduction from racing with an in-flight reservation into an inconsistent state.

## Fallback Policy

- **Bounded retry (`PROVIDER_MAX_RETRIES=1`):** Transient upstream `5xx` errors (`500`, `502`, `503`) and connection errors (`ConnectError`, `NetworkError`) retry at most **once** with short exponential backoff + jitter (`0.25s + jitter`), strictly bounded by `time.monotonic() < deadline` (`PROVIDER_TIMEOUT_SECONDS=20`).
- **Fail fast on non-retryable / quota errors:** Upstream `429` (`provider_quota_exhausted`, mapped to HTTP `503`), `401/403` (`provider_auth_error`, mapped to HTTP `502`), `400` bad requests, and safety/empty responses never retry—preventing retry amplification when the shared Gemini project quota is exhausted or credentials are broken.
- **Timeouts:** Wrapped in `asyncio.wait_for(..., timeout=remaining_deadline)` end-to-end across attempts so a hanging upstream socket cannot keep requests open indefinitely; returns `504 provider_timeout`.
- **Why a second provider was deliberately excluded:** Adding a second LLM provider (e.g., OpenAI/Anthropic or local Ollama) introduces mismatched tokenization/pricing rules, inconsistent system prompt semantics, and extra credential/infra complexity without solving single-key budget correctness. For this weekend scope, failing cleanly with explicit machine-readable error codes (`provider_quota_exhausted` vs `budget_exhausted`) is simpler, safer, and easier to reason about.

## What Was Deliberately Not Built

- **Streaming (`stream=True`)** — Explicitly rejected (`422 unsupported_feature`) to keep token accounting and durable persistence synchronous and exact.
- **Frontend UI** — FastAPI's built-in Swagger UI (`/docs`) and JSON admin endpoints provide full operability with zero frontend hours spent.
- **Multi-provider routing & stretch model router** — Skipped the optional two-model Gemini router because live API project quota verification wasn't available during implementation, and keeping one explicit allowlisted model (`GEMINI_MODEL`) prioritizes rock-solid core invariants over scope expansion.
- **Semantic caching** — Excluded to avoid vector stores, embedding dependencies, and cache-invalidation/budget-accounting ambiguity (e.g., whether cache hits consume budget).
- **Distributed task queues (Celery/Redis)** — Unnecessary for synchronous single-request proxying; an in-process `asyncio.Semaphore` plus PostgreSQL handles concurrency cleanly.
- **Multi-tenant user/RBAC auth** — Admin bearer secret (`ADMIN_API_KEY`) + per-caller virtual keys (`gw_...`) satisfy the gateway threat model without OAuth/user tables.
- **Fine-tuning & enterprise monitoring** — Out of scope; structured JSON stdout logs and `/admin/usage` cover observability.

## Decision I Am Least Confident About

**Consuming a budget unit when the upstream Gemini call fails (no automatic refunds).**

- **Case for keeping current behavior:** A caller sending prompts that repeatedly trigger Gemini timeouts or upstream `500`s still ties up gateway worker capacity, network sockets, and potentially upstream Gemini compute/quota. If failed requests were automatically refunded, a buggy client retry loop (or adversarial caller) could hammer the gateway endlessly for free without ever exhausting its budget.
- **Case against it (why refunds have merit):** From an honest developer's perspective, getting charged 1 unit of a tight lifetime budget because Google had a 503 outage feels unfair—especially for small evaluation budgets (e.g., 5 requests). On transient `503`/`504` errors, refunding the unit (via `UPDATE virtual_keys SET requests_used = GREATEST(0, requests_used - 1)` when `status == 'failed'`) would give callers a much better UX.
- **Conclusion:** For a public/untrusted key boundary, not auto-refunding protects the shared Gemini key better; in a paid B2B product with trusted customers, I would refund `502/503` failures caused clearly by upstream infrastructure while capping abuse via per-minute rate limiting.

## Where the System Breaks

1. **Shared Gemini project quotas:** All virtual keys share one Google AI Studio project's RPM/TPM/RPD limits. One noisy key within its own budget can still trigger upstream `429` for other keys.
2. **Process crash (`SIGKILL`/OOM) mid-provider-call:** Because the `pending` usage row commits before calling Gemini, a worker crash mid-flight leaves `status = 'pending'` permanently, consuming 1 budget unit with unknown token usage.
3. **Incomplete accounting after upstream timeouts:** If an upstream request times out at `20s`, Gemini may have already generated tokens server-side, yet the gateway receives no `usage_metadata` (`usage_metadata_available = False`, null tokens/cost). Our summary flags this via `requests_with_unavailable_usage_metadata` and `accounting_complete = False`.
4. **Database unavailability:** By design, the gateway fails closed (`503 database_unavailable`) if PostgreSQL is down before budget reservation, and returns `503 usage_persistence_failed` if DB write fails after Gemini responds.
5. **Free-tier hosting constraints:** Render free web services spin down after 15 minutes of inactivity (30–60s cold starts), and Neon free compute scales to zero when idle (~hundreds of milliseconds cold start) with a 100 CU-hour/month cap.
6. **Multi-worker concurrency limits:** `asyncio.Semaphore(PROVIDER_MAX_CONCURRENCY)` is per-process; running multiple Uvicorn workers multiplies the global concurrency cap across workers.

## What I Would Do With One More Week

1. **Per-key sliding-window rate limiting (RPM):** Prevent a single virtual key with a large lifetime budget from starving the shared Gemini project RPM quota for other keys.
2. **Pending-record reconciliation job:** Periodically scan `usage_logs WHERE status = 'pending' AND created_at < NOW() - INTERVAL '2 minutes'` and mark stale rows `failed` (`error_code = 'worker_crash_or_abandoned'`) so operators can distinguish active in-flight requests from crashed ones.
3. **Token/USD pre-reservation & settlement:** Reserve worst-case cost (`prompt_tokens + max_output_tokens`) upfront and reconcile exact delta after completion for paid-tier billing support.
4. **Optional idempotency keys (`Idempotency-Key` header):** Allow clients to safely retry network drops between client and gateway without double-charging their request budget.
5. **Admin key rotation & expiry:** Support `expires_at` on `virtual_keys` and zero-downtime overlapping key rotation.
