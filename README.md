# Minimal LLM Gateway

A minimal, production-oriented LLM gateway sitting between client applications and Google's Gemini Developer API. It replaces shared raw provider keys with gateway-issued virtual API keys, enforces atomic per-key request budgets in PostgreSQL, logs persistent token usage and estimated spend, and applies bounded retries with strict timeouts.

## What Problem It Solves

Giving clients direct access to an upstream `GEMINI_API_KEY` exposes shared project quotas, leaks server credentials, and makes per-client spend control impossible. This gateway keeps `GEMINI_API_KEY` server-side only, issues revocable `gw_...` virtual keys stored solely as SHA-256 hashes, enforces request caps atomically in PostgreSQL before calling Gemini, and records per-request token usage and cost estimates.

## Architecture

```text
Client
  |
  | Authorization: Bearer gw_...
  v
FastAPI Gateway (app/main.py)
  |-- Request validation & character/token bounds (app/schemas.py, app/services/gateway.py)
  |-- Virtual key lookup via SHA-256 hash (app/dependencies.py, app/security.py)
  |-- Atomic budget reservation + pending usage row [COMMIT] (app/services/budget.py)
  |
  v  (outside DB transaction; bounded by asyncio.Semaphore)
Gemini Provider Adapter (app/providers/gemini.py, google-genai SDK)
  |-- Bounded retry (max 1 retry on transient 5xx/connection error, jittered backoff)
  |-- Strict end-to-end deadline (PROVIDER_TIMEOUT_SECONDS)
  |
  v
Usage Persistence & Cost Estimation [COMMIT] (app/services/usage.py, app/services/pricing.py)
  |
  v
Sanitized JSON Response (or machine-readable error envelope + X-Request-ID)
```

## Technology Stack

- **Runtime & Web:** Python 3.12, FastAPI, Uvicorn, Pydantic v2 / `pydantic-settings`
- **Upstream LLM:** Google Gemini Developer API via official `google-genai` SDK (`>= 3.8.0`)
- **Database & Migrations:** PostgreSQL 16, SQLAlchemy 2.x, `psycopg[binary]` (v3), Alembic
- **Testing & Linting:** Pytest, `pytest-asyncio`, HTTPX, Ruff
- **Deployment & CI:** Docker, Docker Compose, Render (`render.yaml`), Neon PostgreSQL, GitHub Actions

## Local Setup

### 1. Prerequisites

- Python 3.12 (`py -3.12`)
- PostgreSQL 16 (local server or Docker)
- A free-tier Gemini API key from [Google AI Studio](https://aistudio.google.com/api-keys)

### 2. Clone and Install Dependencies

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env` and set your secrets:

```bash
cp .env.example .env
```

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes (live calls / prod) | — | Server-side Google AI Studio API key |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Default Gemini text model |
| `ALLOWED_GEMINI_MODELS` | No | `[GEMINI_MODEL]` | Comma-separated client-selectable allowlist |
| `DATABASE_URL` | Yes | `postgresql+psycopg://postgres:postgres@localhost:5432/llm_gateway` | PostgreSQL URL (`postgres://` / `postgresql://` auto-normalized) |
| `ADMIN_API_KEY` | Yes | — | Admin bearer secret for `/admin/*` endpoints |
| `PROVIDER_TIMEOUT_SECONDS` | No | `20` | Strict end-to-end deadline per request (seconds) |
| `PROVIDER_MAX_RETRIES` | No | `1` | Max retries on transient 5xx / network errors |
| `PROVIDER_MAX_CONCURRENCY` | No | `10` | Max concurrent upstream Gemini calls per worker |
| `MAX_OUTPUT_TOKENS` | No | `512` | Upper bound enforced on `max_tokens` |
| `MAX_INPUT_CHARACTERS` | No | `12000` | Maximum total characters across `messages` |
| `LOG_LEVEL` | No | `INFO` | Root log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `APP_ENV` | No | `development` | `development`, `test`, `staging`, or `production` |
| `CORS_ALLOWED_ORIGINS` | No | `""` | Comma-separated allowed CORS origins (disabled when empty) |

### 4. Initialize the Database

```bash
createdb llm_gateway
alembic upgrade head
```

### 5. Run the Service

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Interactive Swagger documentation is available at `http://127.0.0.1:8000/docs`.

## API Reference & Working Examples

> **Compatibility note:** `POST /v1/chat/completions` is a **minimal OpenAI-inspired non-streaming endpoint**, not a drop-in OpenAI replacement. Unsupported fields (`stream: true`, `tools`, `top_p`, `response_format`, etc.) are explicitly rejected with HTTP `422`.

### Health & Readiness

- `GET /health` — Lightweight liveness check (`{"status": "ok"}`), no secrets exposed.
- `GET /ready` — Executes `SELECT 1` against PostgreSQL without calling Gemini (`200` or `503`).

### Issue a Virtual API Key (Admin)

```bash
curl -s -X POST http://127.0.0.1:8000/admin/keys \
  -H "Authorization: Bearer $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "rentok-demo", "request_budget": 3}'
```

Response (`201 Created`):

```json
{
  "id": "b16f8c0d-3a41-4a47-98b8-d1e8c6781f90",
  "name": "rentok-demo",
  "api_key": "gw_...",
  "key_prefix": "gw_abcdef1...wxyz",
  "request_budget": 3,
  "requests_used": 0,
  "remaining_budget": 3,
  "is_active": true,
  "created_at": "2026-12-14T14:00:00Z"
}
```

Save `api_key` immediately—it is shown only once. You can also use `python scripts/create_demo_key.py --name rentok-demo --budget 3`.

### Call Chat Completions (Client)

```bash
curl -s -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $VIRTUAL_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "messages": [
      {"role": "system", "content": "You are a helpful assistant."},
      {"role": "user", "content": "Explain database indexing in two sentences."}
    ],
    "temperature": 0.3,
    "max_tokens": 200
  }'
```

### Budget Exhaustion Demonstration

Once the 3 admitted requests finish, a 4th request is blocked before calling Gemini (`429 Too Many Requests`):

```json
{
  "error": {
    "code": "budget_exhausted",
    "message": "This API key has reached its request budget.",
    "request_id": "req_..."
  }
}
```

### Query Usage & Spend

- **Caller self-service:** `curl -s http://127.0.0.1:8000/v1/usage -H "Authorization: Bearer $VIRTUAL_API_KEY"`
- **Admin per-key inspection (paginated):** `curl -s "http://127.0.0.1:8000/admin/usage?key_id=<KEY_UUID>&limit=50&offset=0" -H "Authorization: Bearer $ADMIN_API_KEY"`
- **List keys (masked prefixes):** `curl -s http://127.0.0.1:8000/admin/keys -H "Authorization: Bearer $ADMIN_API_KEY"`
- **Update budget:** `curl -s -X PATCH http://127.0.0.1:8000/admin/keys/<KEY_UUID> -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" -d '{"request_budget": 10}'`
- **Soft-revoke key:** `curl -s -X DELETE http://127.0.0.1:8000/admin/keys/<KEY_UUID> -H "Authorization: Bearer $ADMIN_API_KEY"`

## Testing

All automated tests run against a real PostgreSQL database (never SQLite) and use mocked/fake provider doubles so `pytest` never spends Gemini API quota.

```bash
# 1. Lint
ruff check app tests scripts migrations

# 2. Ensure test DB exists and run the full suite
createdb llm_gateway_test
TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/llm_gateway_test" pytest -v
```

### Opt-in Live Smoke Test

When you have a running server and `GEMINI_API_KEY` configured:

```bash
python scripts/smoke_test.py --base-url http://127.0.0.1:8000
```

Pass `--skip-completion` to verify `/health`, `/ready`, 401 rejection, key issuance, and revocation without calling Gemini.

## Deployment (Render + Neon Free Tier)

> **Status:** Deployment manifests (`Dockerfile`, `docker-compose.yml`, `render.yaml`) are configured and ready, while live cloud provisioning and public URL verification require account credentials (`GEMINI_API_KEY`, Neon `DATABASE_URL`, and Render account access).

### Option A: Render + Neon PostgreSQL (Recommended Free Tier)

1. Create a free PostgreSQL database on [Neon](https://neon.tech) and copy its `postgresql://...` connection string (with `?sslmode=require`).
2. Create a free Gemini API key in [Google AI Studio](https://aistudio.google.com/api-keys).
3. Push this repository to GitHub, then create a new **Blueprint** or **Web Service** on [Render](https://render.com) pointing to `render.yaml`:
   - Build Command: `pip install -r requirements.txt`
   - Pre-Deploy Command: `alembic upgrade head`
   - Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - Health Check Path: `/health`
4. Set the secret environment variables in Render (`sync: false` in `render.yaml`):
   - `GEMINI_API_KEY`
   - `DATABASE_URL` (your Neon connection string)
   - `ADMIN_API_KEY` (generate via `python -c "import secrets; print(secrets.token_urlsafe(32))"`)
5. Verify the deployed service using `python scripts/smoke_test.py --base-url https://<your-service>.onrender.com`.

### Option B: Docker Compose

```bash
cp .env.example .env
# Edit .env with GEMINI_API_KEY and ADMIN_API_KEY
docker compose up --build
```

## Known Limitations

- **Request-based budgets:** Caps request count rather than total tokens or USD spend, so very short and `MAX_OUTPUT_TOKENS` responses both consume 1 request unit.
- **Failed upstream requests consume 1 budget unit:** Admitted requests that fail or time out at Gemini are not auto-refunded (prevents retry-abuse loops against upstream quota).
- **Orphaned `pending` records on crash:** If a worker is killed mid-request (`SIGKILL`/OOM) after committing the reservation and before finalizing `usage_logs`, that row stays `status = "pending"` until reconciled externally.
- **Single-project Gemini free-tier quotas:** All virtual keys share the upstream Google Cloud project's RPM/TPM/RPD limits.
- **Free-tier hosting cold starts:** Render Free Web Services sleep after 15 minutes of inactivity (~30–60s cold start), and Neon Free computes scale to zero after idle periods (~hundreds of ms wake-up).
