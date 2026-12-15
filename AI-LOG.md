# AI-LOG.md

This log was maintained incrementally across the project rather than reconstructed after completion.

---

## Development Timeline & Actual AI Usage

### Phase 1 — Research & Environment Setup
- **Tools & models used:** Antigravity agent (Gemini 4 Hydrogen) working directly inside `d:\assignment`, verified against live official Google documentation (`https://ai.google.dev/gemini-api/docs/models`, `https://ai.google.dev/gemini-api/docs/pricing`, `https://aistudio.google.com/docs/interactions.md`, `https://aistudio.google.com/docs/text-generation.md`, and `https://raw.githubusercontent.com/google-gemini/gemini-skills/main/skills/gemini-api-dev/SKILL.md`).
- **Official model & pricing verification (2026-12-14):**
  - Confirmed current supported free-tier Gemini text models: `gemini-3.5-flash-lite` ($0.30/1M input, $2.50/1M output including thinking tokens), `gemini-3.1-flash-lite` ($0.25/$1.50), `gemini-3.8-flash` ($0.75/$3.75 intro through 2026-12-31, then $1.50/$7.50), and `gemini-4-hydrogen` ($1.50/$7.50).
  - Selected `gemini-3.5-flash-lite` as the default `GEMINI_MODEL` because Google's docs explicitly recommend it alongside `gemini-4-hydrogen` for new projects, it supports free-tier usage at the lowest cost tier, and it still honors `temperature` (whereas Gemini 4 and 3.6+ ignore custom sampling params).
- **Environment setup:** Installed Python 3.12.10 via `winget` (`Python.Python.3.12`) and downloaded official EnterpriseDB PostgreSQL 16.16 Windows x64 binaries in userspace so Alembic migrations and all PostgreSQL concurrency tests ran against real PostgreSQL 16 instead of SQLite.

### Phase 2–5 — Schema, Auth, Atomic Budgets, Gemini Adapter & Usage Logging
- **What AI generated:** Project scaffold (`app/`), SQLAlchemy 2.x models (`VirtualKey`, `UsageLog`), Alembic initial migration `0001_initial_schema`, SHA-256 virtual key generation & constant-time admin verification (`app/security.py`), atomic `UPDATE ... RETURNING` reservation (`app/services/budget.py`), pricing calculator (`app/services/pricing.py`), Gemini provider adapter (`app/providers/gemini.py`), and FastAPI routes (`app/routes/`).
- **Actual SDK surprises caught by inspecting installed `google-genai 3.9.0` source:**
  1. Inspecting `google.genai._api_client` showed that `HttpRetryOptions.attempts` defaults to **5** and `http_status_codes` defaults to `[408, 429, 500, 502, 503, 504, 529]`—meaning the SDK would silently retry `429` quota errors and multiply gateway retries (`2 * 5 = 10` calls) unless explicitly overridden with `HttpRetryOptions(attempts=1)`.
  2. Inspecting `google.genai.errors` and `_api_client._HTTPX_TRANSIENT_EXC` showed `google-genai 3.9.0` depends on both `httpx` and `httpx2` (`httpx2.TimeoutException`, `httpx2.ConnectError`). Catching only `httpx` exceptions would have missed `httpx2` network/timeout exceptions.
  3. Inspecting `types.Part.from_text` confirmed keyword-only `text=` parameter and `part.thought` boolean flag on thought parts, preventing internal reasoning parts from leaking into assistant text.

### Phase 6 — Testing, Linting & Bug Fixes
- **Issues caught and fixed during testing:**
  - `migrations/versions/0001_initial_schema.py` initially declared both `sa.UniqueConstraint("key_hash")` and `op.create_index(..., unique=True)` on `key_hash` and `request_id`; removed the redundant `UniqueConstraint` to avoid duplicate unique indexes in PostgreSQL.
  - `ruff check` flagged `UP041` (`asyncio.TimeoutError` alias in Python 3.12), exception naming (`N818`), import sorting (`I001`), and long lines (`E501`); all fixed cleanly.
  - `pytest` initially raised `ModuleNotFoundError: No module named 'app'` until `pythonpath = ["."]` was added to `pyproject.toml`.
  - Local `pg_ctl start` terminated when the PowerShell command session ended; solved by running `postgres.exe` as a managed daemon during test runs.
- **Verification completed:**
  - `ruff check app tests scripts migrations` passed (`All checks passed!`).
  - `alembic upgrade head` and `alembic check` passed against PostgreSQL 16.
  - `pytest -v` passed **30 / 30 tests** against real PostgreSQL 16 (including 10-way concurrent HTTP burst race, 10-thread barrier reservation race, and concurrent admin budget reduction race).
  - Live Uvicorn HTTP smoke test (`scripts/smoke_test.py --skip-completion`) verified `/health`, `/ready`, `/docs`, `/openapi.json`, 401 unauthenticated rejection, key issuance, and revocation.

### Phase 7–8 — Deployment Config, Live Integration Verification & Documentation
- Added `.github/workflows/ci.yml`, `Dockerfile`, `.dockerignore`, `docker-compose.yml`, and `render.yaml`.
- **Live integration bugs caught & fixed when wiring real credentials (2026-12-15):**
  1. Booting `uvicorn app.main:app` against a real `.env` file uncovered a `pydantic-settings` startup crash (`SettingsError: error parsing value for field "CORS_ALLOWED_ORIGINS"` -> `JSONDecodeError`) because `pydantic-settings` attempts `json.loads()` on `list[str]` fields before `@field_validator(..., mode="before")` runs. Fixed in `app/config.py` using `Annotated[list[str], NoDecode]` plus a regression test in `tests/test_gateway.py`.
  2. Verified the live Gemini API key (`AQ.` prefix) and expanded `app/logging_config.py`'s `SecretRedactingFilter` regexes to redact `AQ.` credentials alongside `gw_` and `AIza` keys.
  3. Made `scripts/smoke_test.py` revoke temporary smoke-test keys inside a `finally` block so failed smoke runs never leave active test keys behind.
- **Live end-to-end verification completed:**
  - Ran `alembic upgrade head` and `alembic check` against the live remote PostgreSQL database (`db.prisma.io`).
  - Observed both real upstream `503` retry recovery/error mapping and live `gemini-3.5-flash-lite` completion via `scripts/smoke_test.py`: `/health`, `/ready`, `401` rejection, key creation, live completion (`39` total tokens, `$0.00006450` paid-tier equivalent), `429 budget_exhausted`, PostgreSQL usage persistence, and soft revocation all succeeded.
- **Remaining item:** Live Render web service hosting URL still requires deploying from the Render dashboard using your account access.

---

## Mandatory Assignment Questions

### 1. Which AI tools and models were used, and for what?
I used the Antigravity coding agent (running Gemini 4 Hydrogen) directly in the `d:\assignment` workspace for architecture planning, researching current Gemini API documentation, scaffolding FastAPI/SQLAlchemy/Alembic code, writing Pytest unit/concurrency tests, generating Docker/CI/Render configs, and drafting documentation.

### 2. One place where AI was actually wrong or misleading and how it was caught
During research, initial web search summaries for `google-genai` omitted two critical defaults in the actual `google-genai 3.9.0` SDK:
1. Web examples showed setting `HttpRetryOptions` only when wanting retries, without warning that the SDK defaults to **5 attempts including HTTP `429`** when `retry_options` is omitted (`retry_args` in `_api_client.py`).
2. Web error-handling guides mentioned only `APIError`/`ClientError`/`ServerError` and `httpx`, missing that `google-genai 3.9.0` also raises `httpx2.TimeoutException` and `httpx2.ConnectError`.

Both were caught by directly inspecting the installed `.venv` source (`inspect.getsource` on `google.genai._api_client` and `google.genai.errors`), which led directly to passing `HttpRetryOptions(attempts=1)` and catching both `httpx` and `httpx2` exceptions in `app/providers/gemini.py` (verified in `tests/test_resilience.py`).

### 3. One place where I genuinely overrode an AI suggestion and why
When researching Google's latest documentation (`gemini-api-dev/SKILL.md` and `interactions.md`), the SDK guidance pushed the newer stateful **Interactions API** (`client.interactions.create`) paired with `gemini-4-hydrogen` as the default path. I deliberately went with the stateless **`client.aio.models.generate_content`** endpoint and **`gemini-3.5-flash-lite`** as the default model (`app/providers/gemini.py`, `app/config.py`) instead:
- `interactions.create` stores conversation state on Google's servers by default (`store=True`), whereas a stateless gateway should not retain caller message threads upstream when not requested.
- Official Gemini docs note that Gemini 4 / 3.6+ models ignore custom `temperature` values and return deprecation warnings, whereas `gemini-3.5-flash-lite` honors `temperature` from the OpenAI-style request body and has the lowest Flash-Lite paid-equivalent cost tier.
- `generate_content` surfaces explicit per-candidate `finish_reason`, `prompt_feedback.block_reason`, and `usage_metadata` in a single stateless response, which simplifies safety-block detection and token persistence.

I also kept the scope strictly to one explicit allowlisted model rather than building the optional multi-model stretch router so core concurrency and accounting invariants stayed simple and thoroughly tested.

### 4. How I stayed in control of secrets, budget enforcement, and provider integration
- **Secrets:** Verified `.gitignore` excludes `.env`, checked `git status` and `git diff` before every commit, kept `GEMINI_API_KEY` and `ADMIN_API_KEY` wrapped in `pydantic.SecretStr`, used SHA-256 hashing (`app/security.py`) so plaintext `gw_...` keys never touch PostgreSQL, added a log redaction filter (`app/logging_config.py`), and verified via `tests/test_auth.py` and `tests/test_gateway.py` that keys never appear in DB rows, HTTP responses, or logs.
- **Budget enforcement:** Wrote and verified the exact SQL `UPDATE virtual_keys ... WHERE is_active = TRUE AND requests_used < request_budget RETURNING ...` plus PostgreSQL `CHECK` constraints (`requests_used <= request_budget`), and proved correctness under real PostgreSQL 16 concurrency (`tests/test_concurrency.py`).
- **Provider integration:** Audited `google-genai 3.9.0` source directly, disabled SDK retries (`attempts=1`), verified message mapping and `part.thought` filtering, and tested every error class (`429`, `401`, `400`, `503`, timeouts, safety blocks, missing metadata) in `tests/test_resilience.py`.

### 5. Something I genuinely learned during this assignment and how I learned it
Two backend mechanics became concrete while building and verifying this gateway hands-on:
1. **Separating PostgreSQL transaction boundaries from external HTTP calls:** Initially, it is tempting to keep a single DB transaction open across validation, Gemini call, and logging. Tracing what happens under 10 concurrent requests showed that holding a PostgreSQL row lock/session open across a multi-second external API call stalls other requests and risks exhausting the connection pool. Splitting execution into two committed transactions—atomic `UPDATE virtual_keys ... RETURNING` + `INSERT usage_logs(status='pending')` before calling Gemini, followed by `UPDATE usage_logs` afterward—and testing it with 10 simultaneous requests and a 10-thread `Barrier` against real PostgreSQL 16 (`tests/test_concurrency.py`) made row-level locking and TOCTOU prevention click in practice.
2. **Auditing SDK internals before wrapping a provider:** Reading `google-genai 3.9.0`'s installed `_api_client.py` and `types.py` showed non-obvious defaults (`HttpRetryOptions.attempts=5` retrying `429`, `timeout` in milliseconds, `httpx2` exceptions alongside `httpx`, and `thoughts_token_count` billed separately from `candidates_token_count`) that would have caused hidden retry amplification or double-counting bugs if assumed from high-level docs alone.
