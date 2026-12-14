# AI-LOG.md

This log is maintained incrementally across the project rather than reconstructed after completion.

> **[REVIEW NOTE FOR AUTHOR]:** Sections marked `[AUTHOR TO COMPLETE]` require your personal experience, verification, or judgment before submitting the repository.

---

## Development Timeline & Actual AI Usage

### Phase 1 — Research & Environment Setup

- **Tools & models used:** Antigravity agent (Gemini 4 Hydrogen) inside the workspace (`d:\assignment`), combined with direct HTTP verification against official Google documentation (`https://ai.google.dev/gemini-api/docs/models`, `https://ai.google.dev/gemini-api/docs/pricing`, `https://aistudio.google.com/docs/interactions.md`, `https://aistudio.google.com/docs/text-generation.md`, and `https://raw.githubusercontent.com/google-gemini/gemini-skills/main/skills/gemini-api-dev/SKILL.md`).
- **Official documentation verified before coding:**
  - Confirmed current supported Gemini free-tier text models as of 2026-12-14: `gemini-3.5-flash-lite` (stable, lowest-cost Flash-Lite model; paid tier equivalent $0.30 / 1M input tokens, $2.50 / 1M output tokens including thinking tokens), `gemini-3.1-flash-lite` ($0.25 / $1.50), `gemini-3.8-flash` ($0.75 / $3.75 introductory through 2026-12-31, then $1.50 / $7.50), and `gemini-4-hydrogen` ($1.50 / $7.50).
  - Confirmed legacy models (`gemini-1.5-*`, `gemini-2.0-*`, `gemini-2.5-flash`) are deprecated/legacy in Google's docs; selected `gemini-3.5-flash-lite` as the default gateway model because it is fast, available on the free tier, and supports standard sampling configuration (`temperature`), while also supporting `gemini-4-hydrogen`, `gemini-3.8-flash`, and `gemini-3.1-flash-lite` in the explicit model allowlist.
  - Confirmed `google-genai >= 3.8.0` (PyPI latest `3.9.0`) SDK exception hierarchy (`google.genai.errors.APIError`, `ClientError`, `ServerError`) and `HttpOptions` / `HttpRetryOptions`.
  - Confirmed hosting constraints: Render free web services spin down after 15 minutes of inactivity (512 MB RAM, 750 hours/month), and Render's native free PostgreSQL expires after 30 days, whereas Neon free tier provides persistent serverless PostgreSQL (1 GB storage, 100 CU-hours/month).
- **Environment catches during setup:**
  - The machine initially had Python 3.11.9 installed rather than Python 3.12 (`pyproject.toml` targets Python 3.12), so Python 3.12.10 was installed via `winget` (`Python.Python.3.12`) and `.venv` was created with Python 3.12.10.
  - Neither Docker nor PostgreSQL was installed locally. To avoid relying solely on SQLite for concurrency testing, official EnterpriseDB PostgreSQL 16 Windows x64 binaries are being configured locally in userspace for real PostgreSQL integration tests.

---

## Mandatory Assignment Questions (Living Draft)

### 1. Which AI tools and models were used, and for what?
*(Being updated incrementally across phases — see timeline above.)*

### 2. One place where AI was actually wrong or misleading and how it was caught
*(Tracked as errors/corrections occur during implementation and testing.)*

### 3. One place where I genuinely overrode an AI suggestion and why
- `[AUTHOR TO COMPLETE]` — Add any architecture/product override you made during review, or confirm any design choices adjusted during review.

### 4. How I stayed in control of secrets, budget enforcement, and provider integration
*(Documented with exact verification steps as those modules are built and tested.)*

### 5. Something I genuinely learned during this assignment and how I learned it
- `[AUTHOR TO COMPLETE]` — Summarize what you personally learned and verified when reviewing the code and running the live deployment.
