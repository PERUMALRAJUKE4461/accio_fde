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
| `LLM_ENABLED` | `false` | Use the LLM fallback for messages the rules can't read with certainty |
| `LLM_PROVIDER` / `LLM_API_KEY` / `LLM_MODEL` | – | LLM settings (key is secret) |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible `/chat/completions` endpoint |
| `LLM_TIMEOUT_S` | `8` | Per-call timeout (one retry on 5xx/timeout/bad JSON) |
| `LLM_PRICE_IN_USD_PER_MTOK` / `LLM_PRICE_OUT_USD_PER_MTOK` | `0.15` / `0.60` | Token prices for the ₹ cost per message |
| `USD_INR` | `85` | Conversion for cost reporting |
| `LLM_DAILY_BUDGET_INR` | `300` | Above this (since IST midnight) the LLM is skipped; rules only |
| `EVAL_SYNC_BUDGET_S` | `25` | Max seconds an eval/chat request spends before replying (`write_pending` if the TMS is slow) |
| `EVAL_RATE_LIMIT_PER_MIN` / `CHAT_RATE_LIMIT_PER_MIN` | `120` / `30` | Per-IP (eval) and per-chat-token (chat) limits |
| `QUIET_HOURS_START` / `QUIET_HOURS_END` | `21` / `8` | IST hours when background jobs send nothing |
| `OPENINGS_INTERVAL_S` / `REMINDER_JOB_INTERVAL_S` | `15` / `60` | Job intervals for openings and reminders |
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
Mounted only when `ENABLE_EVAL_HOOKS=true` (otherwise both routes are 404). Each call is
synchronous: the reply comes back only after any TMS write has been confirmed (or after
`EVAL_SYNC_BUDGET_S`, with an honest "still confirming" message).

```bash
# Start: we fetch the NDR with YOUR key, create a conversation, return the opening message.
curl -s -X POST "$APP/api/eval/conversations" -H 'Content-Type: application/json' \
  -d '{"awb":"DLV123456789","tms_api_key":"<your sandbox key>"}'
# → {"conversation_id":"6f1c…","messages":[{"text":"Hi! …"}]}

# Customer turn: reply(ies) from the agent.
curl -s -X POST "$APP/api/eval/conversations/6f1c…/messages" -H 'Content-Type: application/json' \
  -d '{"text":"kal shaam ko bhej do"}'
# → {"messages":[{"text":"…"}]}
```

- The grader's key is used for every TMS call of that conversation (an isolated eval tenant,
  never polled; our own `TMS_API_KEY` is not used).
- Starting the same AWB again supersedes the previous conversation and returns a new id.
- Errors: 422 bad body, 404 unknown AWB / conversation, 401 bad key, 503 TMS unavailable, 429 rate limit.
- Smoke test a deployment: `python scripts/eval_smoke.py --base-url https://<app>` (prints PASS/FAIL).

## Deployment
See [DEPLOY.md](DEPLOY.md).
