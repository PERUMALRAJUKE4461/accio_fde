# Dellivery NDR Rescue

## Overview
An agent that reaches customers after a failed COD delivery (NDR) over chat in English, Hinglish, Hindi
and Tamil, fixes what can be fixed (re-attempt slot, address, pay online, return, opt-out), and
writes the outcome back to Dellivery's TMS with idempotent, verified writes. Ops can watch and take over
any conversation. *Status: Module 0 (skeleton).*

## Live link
TODO: `https://<app>.up.railway.app` (health: `/healthz`, console: `/console`)

## Demo credentials
TODO: ops console password is shared privately (set via `OPS_PASSWORD`).

## Architecture
See [ARCHITECTURE.md](ARCHITECTURE.md). Core principle: *the LLM understands and phrases; deterministic code decides and acts.*

## Local setup
Requires Python 3.12+, Node 22, Docker.
```bash
cp .env.example .env                 # then set APP_ENCRYPTION_KEY and PHONE_HASH_PEPPER (see comments)
docker compose up --build            # app + Postgres on http://localhost:8000
python scripts/seed_demo.py --max-new 25   # from the host; uses DATABASE_URL (compose DB on localhost:5432)
```
Without Docker for the app:
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r backend/requirements-dev.txt
docker compose up -d db
cd backend && alembic upgrade head && uvicorn app.main:app --reload
cd frontend && npm install && npm run dev            # http://localhost:5173 (proxies /api)
```

**Why pip + requirements files (not uv/Poetry):** zero extra tooling for graders or the Docker image.
Exact pins in `requirements.txt` give reproducible installs, and the build is plain `pip install`.
uv would be faster but adds a tool to explain and install. For one service with ~10 deps, speed isn't the bottleneck.

## Environment variables
| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | local compose DB | Postgres URL (Neon `postgres://…?sslmode=require` auto-converted to asyncpg) |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | TMS sandbox |
| `TMS_API_KEY` | – | Our own tenant key (secret) |
| `TMS_RATE_LIMIT_PER_MIN` | `30` | Per-key TMS limit |
| `LLM_PROVIDER` / `LLM_API_KEY` / `LLM_MODEL` | – | LLM settings (key is secret) |
| `ENABLE_EVAL_HOOKS` | `false` | Mounts `/api/eval/*` for graders (`true` on live) |
| `OPS_PASSWORD` | – | Ops console login (secret) |
| `APP_BASE_URL` | `http://localhost:8000` | Public URL for chat links |
| `APP_VERSION` | `0.1.0` | Reported by `/healthz` |
| `APP_ENCRYPTION_KEY` | – | Fernet key(s) for PII at rest (secret; comma-separated for rotation) |
| `PHONE_HASH_PEPPER` | – | HMAC pepper for phone hashes used by opt-out matching (secret) |
| `REMINDER_AFTER_MINUTES` | `30` | Single reminder delay |
| `ENABLE_SCHEDULER` | `true` | Run background jobs (poller) in this process |
| `POLL_INTERVAL_SECONDS` | `120` | NDR poller interval |
| `POLL_MAX_PAGES` | `50` | Max list pages per sweep |
| `POLL_MAX_NEW_PER_SWEEP` | `25` | Max new NDRs ingested per sweep (demo cost cap) |
| `PILOT_BRANDS` | empty | Optional comma-separated brand allowlist for polling |
| `TEST_DATABASE_URL` | – | Tests only: separate Postgres DB (truncated by tests) |
| `LOG_LEVEL` | `INFO` | JSON log level |
| `FRONTEND_DIST_DIR` | `frontend/dist` | Built SPA location (`/app/static` in Docker) |

## Testing
```bash
ruff check .
pytest -q                     # unit tests; DB tests skip unless TEST_DATABASE_URL is set
TEST_DATABASE_URL=postgresql+asyncpg://ndr:ndr@localhost:5432/ndr_test pytest -q   # full suite
```

## Eval hooks
With `ENABLE_EVAL_HOOKS=true`:
- `POST /api/eval/conversations` `{"awb","tms_api_key"}` → `{"conversation_id","messages":[{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` `{"text"}` → `{"messages":[{"text"}]}` (replies after TMS write-back)

Currently stubs returning 501 (implemented in M4).

## Deployment
See [DEPLOY.md](DEPLOY.md).
