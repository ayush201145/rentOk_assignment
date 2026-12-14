# Interview Preparation Guide — Minimal LLM Gateway

Concise technical study guide and likely follow-up Q&A grounded strictly in this repository's implemented architecture.

---

## Core Concepts Cheat Sheet (Mapped to Repository Files)

1. **Why an LLM Gateway is needed:** Centralizes upstream provider secrets (`GEMINI_API_KEY`), enforces per-caller virtual keys and budgets before calling Google, standardizes sanitized error codes, and produces a persistent audit/usage trail (`app/main.py`, `app/services/gateway.py`).
2. **Virtual API keys vs. provider keys:** Callers authenticate with gateway-issued `gw_<token>` secrets (`app/security.py`). The upstream `GEMINI_API_KEY` exists only in server environment variables (`app/config.py`) and never reaches clients, DB tables, logs, or error payloads.
3. **Hashing vs. encryption:** Virtual keys are high-entropy CSPRNG tokens (`secrets.token_urlsafe(32)`), so they do not need reversible encryption or slow password-stretching (`bcrypt`/`argon2`). We store a fast, indexed SHA-256 hex digest (`virtual_keys.key_hash`) for O(1)/B-tree lookup (`app/security.py`, `app/services/keys.py`).
4. **Request-based vs. token-based budgets:** Free-tier Gemini limits are request/rate-based (RPM/RPD), and token counts are unknown before generation. Counting integer requests gives deterministic pre-call enforcement without pre-flight tokenizer drift or negative-balance clawbacks (`app/models.py`, `app/services/budget.py`).
5. **Atomic SQL updates:** `reserve_budget_and_create_pending_log` executes `UPDATE virtual_keys SET requests_used = requests_used + 1 WHERE id = :key_id AND is_active = TRUE AND requests_used < request_budget RETURNING ...` (`app/services/budget.py`). PostgreSQL row locks serialize simultaneous writers so `requests_used` never exceeds `request_budget`.
6. **Race conditions:** A naive `SELECT` followed by `UPDATE` has a TOCTOU (time-of-check to time-of-use) race where concurrent readers both observe remaining budget `1` and both call Gemini. Our atomic `UPDATE` plus DB `CHECK (requests_used <= request_budget)` eliminates that race (`tests/test_concurrency.py`).
7. **PostgreSQL transactions:** Reservation (`TX 1`: `UPDATE virtual_keys` + `INSERT usage_logs(status='pending')`) commits **before** calling Gemini (`app/services/gateway.py`). Finalization (`TX 2`: `UPDATE usage_logs`) runs after Gemini finishes. Never holding a DB transaction/lock across a 1–20s LLM HTTP call avoids connection-pool starvation.
8. **Provider retries & timeouts:** `GeminiProvider` explicitly sets `HttpRetryOptions(attempts=1)` to disable `google-genai`'s default 5-attempt retry loop (`app/providers/gemini.py`). `app/services/gateway.py` applies `PROVIDER_MAX_RETRIES=1` only on transient `5xx`/network errors with jittered backoff, bounded by `asyncio.wait_for` using a single end-to-end `time.monotonic()` deadline (`PROVIDER_TIMEOUT_SECONDS`).
9. **Gemini token accounting:** `extract_gemini_response` reads `prompt_token_count`, `candidates_token_count`, `thoughts_token_count`, and `total_token_count` (`app/providers/gemini.py`), filtering out `part.thought == True` text parts. `calculate_cost_estimate` bills `thinking_tokens` at the output token rate per Gemini pricing rules without double-counting (`app/services/pricing.py`).
10. **Usage logging:** Every admitted request starts as `status='pending'` and updates to `'success'` or `'failed'` with token counts, `estimated_cost_usd` (`0.0` free tier), `equivalent_paid_cost_usd`, `provider_attempts`, `latency_ms`, and `error_code`. Prompts and responses are not stored (`app/models.py`, `app/services/usage.py`).
11. **Idempotency limitations:** The gateway does not yet accept a client `Idempotency-Key` header, so if a client's HTTP connection drops after reservation and the client retries, the second request consumes a second budget unit. Within a single request, gateway-side retries share one `request_id` and consume only one unit.
12. **Database indexing:** `virtual_keys.key_hash` is unique-indexed for fast auth; `usage_logs.request_id` is unique-indexed for fast finalization; `usage_logs(key_id, created_at)` and `usage_logs(key_id, status)` optimize paginated history and summary aggregations (`app/models.py`, `migrations/versions/0001_initial_schema.py`).
13. **Failure recovery:** DB down before reservation -> `503 database_unavailable` (fails closed, 0 Gemini calls). DB down after Gemini responds -> `503 usage_persistence_failed` (`pending` row preserved for reconciliation). Worker crash mid-call -> `pending` row remains inspectable in `/admin/usage`.
14. **Deployment architecture:** FastAPI + Uvicorn in Docker / Render Free Web Service (`alembic upgrade head` in `preDeployCommand`), backed by Neon Serverless PostgreSQL (`pool_pre_ping=True` for scale-to-zero resilience) and Google AI Studio Gemini Free Tier (`render.yaml`, `Dockerfile`).
15. **Scaling to production traffic:** Add Redis sliding-window RPM rate limiting per key, an async stale-`pending` reconciliation worker, horizontal stateless gateway replicas behind a load balancer, read replicas or buffered event streaming for `usage_logs`, and paid-tier token/USD hold-and-settle accounting.

---

## 20 Likely Follow-Up Interview Questions

1. **Why not just validate budget in Python after querying `VirtualKey`?**
   Because two concurrent requests on different async tasks or workers would both read `requests_used < request_budget`, pass validation, and both call Gemini (`SELECT` -> `UPDATE` TOCTOU race). Putting the predicate inside PostgreSQL's atomic `UPDATE ... WHERE ... RETURNING` forces PostgreSQL to serialize updates on that row.

2. **Why commit the `pending` row *before* calling Gemini instead of keeping one transaction open until Gemini responds?**
   An LLM request takes 0.5–20 seconds. Holding a PostgreSQL transaction and row lock open that long stalls concurrent requests on that key and exhausts the 10-connection pool under modest load. Committing `pending` first also guarantees an audit trail even if the worker crashes mid-request.

3. **Why did you use `SHA-256` instead of `bcrypt` or `Argon2` for virtual API keys?**
   `bcrypt`/`Argon2` are intentionally slow to resist brute-forcing low-entropy user passwords. Our virtual keys have 256 bits of CSPRNG randomness (`secrets.token_urlsafe(32)`), making brute-force infeasible, while SHA-256 lets us look up keys directly by indexed hash on every API request without adding 50–100ms of CPU latency per call.

4. **How do you prevent `ADMIN_API_KEY` timing attacks?**
   `verify_admin_secret` in `app/security.py` uses `hmac.compare_digest` on UTF-8 encoded bytes rather than `==`.

5. **What happens if an admin lowers `request_budget` at the exact moment a request reserves a unit?**
   `update_key_budget` (`app/services/keys.py`) runs `UPDATE virtual_keys SET request_budget = :new_budget WHERE id = :key_id AND requests_used <= :new_budget`, and the table also enforces `CHECK (requests_used <= request_budget)`. PostgreSQL locks the row, so either the update happens first (forcing the concurrent reservation to see the lower budget) or the reservation commits first (causing the budget reduction to fail cleanly with `409 budget_below_usage`).

6. **How did you test that concurrency actually works?**
   `tests/test_concurrency.py` runs against real PostgreSQL 16 (not SQLite) in two ways: firing 10 overlapping `asyncio.gather` HTTP requests when 1 budget unit remains (verifying 1 x `200`, 9 x `429`, 1 provider call), and launching 10 OS threads behind a `threading.Barrier(10)` opening independent PostgreSQL connections.

7. **Why do failed provider requests still consume a budget unit?**
   To prevent runaway retry loops or malicious callers from consuming gateway compute and upstream Gemini quota for free. The trade-off (discussed in `DECISIONS.md`) is fairness when Google returns a transient `503`.

8. **What if Gemini times out at 20s—did Google still process the prompt?**
   Potentially yes. Once our HTTP request leaves the gateway, Gemini may generate tokens before our client deadline expires. Because `usage_metadata` isn't returned on timeout, we store `NULL` tokens/cost, set `usage_metadata_available = False`, and surface `accounting_complete = False` in `/admin/usage` and `/v1/usage` rather than faking zeros.

9. **Why did you disable retries inside the `google-genai` SDK?**
   Reading `google.genai._api_client.py` revealed `HttpRetryOptions.attempts` defaults to 5 and retries `429` by default. Leaving it enabled would multiply our application's 1 retry into up to 10 upstream calls and violate our fail-fast rule on `429` quota exhaustion. Setting `HttpRetryOptions(attempts=1)` keeps retry logic in one place (`app/services/gateway.py`).

10. **Why did you map Gemini `429` to gateway HTTP `503` (`provider_quota_exhausted`) instead of `429`?**
    Callers need to distinguish "your virtual key ran out of budget" (`429 budget_exhausted`) from "the upstream Gemini project rate limit is temporarily full" (`503 provider_quota_exhausted`). Using distinct HTTP codes and machine-readable `error.code` values prevents callers from misdiagnosing upstream congestion as key exhaustion.

11. **How do you ensure a retry doesn't charge the virtual key twice?**
    Budget reservation happens once per logical HTTP request in `process_chat_completion` before `_call_provider_with_retries` runs. Retries loop inside `_call_provider_with_retries`, increment `provider_attempts`, and update the single `usage_logs` row keyed by `request_id`.

12. **How does your gateway avoid double-counting thinking tokens?**
    In `google-genai` `UsageMetadata`, `candidates_token_count` holds visible output tokens and `thoughts_token_count` holds reasoning tokens separately. `calculate_cost_estimate` (`app/services/pricing.py`) sums `output_tokens + thinking_tokens` once at the output token rate, and only falls back to `total_tokens - input_tokens` when `thinking_tokens` isn't broken out separately.

13. **Why did you filter out `part.thought == True` in `extract_gemini_response`?**
    Thinking-capable models can emit thought summary parts inside `candidate.content.parts`. Filtering `if getattr(part, "thought", False): continue` prevents internal reasoning summaries from leaking into the assistant response `content`.

14. **Why `extra='forbid'` on `ChatCompletionRequest`?**
    Accepting OpenAI fields like `tools`, `top_p`, or `response_format` and silently ignoring them misleads callers about model behavior. `extra='forbid'` ensures unsupported features fail loudly with `422 invalid_request`.

15. **What happens if PostgreSQL fails *after* Gemini already returned an answer?**
   `process_chat_completion` catches the persistence failure, logs it, and returns `503 usage_persistence_failed` instead of `200 OK`, because we refuse to confirm a request whose usage wasn't durably recorded. The initial `pending` row remains in PostgreSQL for audit/reconciliation.

16. **How do you ensure `alembic upgrade head` works on Render without putting DB passwords in git?**
    `render.yaml` declares `DATABASE_URL` with `sync: false` and runs `alembic upgrade head` in `preDeployCommand`. `migrations/env.py` reads `os.getenv("DATABASE_URL")` and runs `normalize_database_url` so Render/Neon `postgres://` or `postgresql://` URLs automatically use `postgresql+psycopg://`.

17. **Why Neon + Render instead of Render's free PostgreSQL?**
    Render's free managed PostgreSQL expires after 30 days, whereas Neon's free tier persists across restarts with 1 GB storage and 100 CU-hours/month. Pairing Neon with `pool_pre_ping=True` in SQLAlchemy handles Neon's scale-to-zero reconnects gracefully.

18. **Why do you have both `uvicorn` async routes and a threadpool (`run_in_threadpool`)?**
    Our provider calls use non-blocking `asyncio` (`client.aio.models.generate_content`) with `asyncio.wait_for` and `asyncio.Semaphore`, so 10 slow LLM requests don't consume 10 threads while waiting on Google. Database calls use fast, synchronous SQLAlchemy (`psycopg`) offloaded cleanly to AnyIO's threadpool.

19. **How do you guarantee secrets never leak into logs or error responses?**
    Credentials use `pydantic.SecretStr`, `mask_database_url` redacts DB passwords on startup, `app/errors.py` catches unhandled exceptions with generic messages + `request_id`, and `SecretRedactingFilter` in `app/logging_config.py` masks `gw_...`, `AIza...`, and `Bearer ...` patterns across all log records.

20. **If traffic grew 100x tomorrow, what breaks first?**
    First, Google's shared project-level RPM quota on the Gemini Free Tier (`provider_quota_exhausted`), followed by per-worker `asyncio.Semaphore` not coordinating across multiple Uvicorn replicas, and synchronous per-request PostgreSQL writes becoming a latency bottleneck on remote serverless DBs.
