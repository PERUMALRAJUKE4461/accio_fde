# Dellivery NDR Rescue

## Live demo
- **App:** https://ndr-rescue-4461.azurewebsites.net (health `/healthz`)
- **Ops console:** https://ndr-rescue-4461.azurewebsites.net/console — username `ops`, password `QR_VDPkTdha3` (demo credentials for evaluators; rotated after 31 Jan).
- **Known limitations:** [ARCHITECTURE.md → Known limitations](ARCHITECTURE.md#known-limitations).
- **Try as a customer:** on `/`, pick a failure reason and a language, then **Start chat**. This creates a real sandbox NDR with our TMS key and opens the WhatsApp-style chat. Limits: 5 per hour per IP, a daily cap, and a friendly error if the TMS is down.

Things to type (any script works, and the agent replies in yours):

| Language | Re-attempt | Address fix | Edge cases |
|---|---|---|---|
| English | `Deliver day after tomorrow evening` | `New address: House 14, MG Road, near City Mall, 411021` | `stop wasting my time` (abuse, *not* opt-out) · `STOP` (opt-out) |
| Hinglish | `parso subah theek hai` | `Flat 302, Sector 21, metro station ke paas, 560038` | `Sorry, 411021 hai` (pincode-only correction) |
| Hindi | `कल शाम को भेज दो` | `मकान 7, गांधी नगर, मंदिर के पास, पिनकोड 302001` | `संदेश मत भेजो` (opt-out) |
| Tamil | `நாளை மறுநாள் காலை` | `வீடு 12, பெரிய தெரு, கோவில் அருகில், 600017` | `5 digit pin 60001` → asked again |

Weekdays and clock times work too: `monday 10 am`, `kal 6 baje ke baad`, `सोमवार शाम 6 बजे`, `திங்கள் 6 மணிக்கு மேல்`. An hour that could be am or pm (`6 baje`) is asked back, never guessed.

**Grader walkthrough (about 5 minutes):**
1. Open `/`, choose *Courier couldn't reach me* + *Hinglish*, then **Start chat**. Reply `parso subah`, then `haan`. You get a confirmation with the date. A Sunday is skipped and Monday is offered.
2. In a second tab, open `/console` and sign in. The new conversation appears at the top within about 3 s without a reload. Status chips show state, mode and language.
3. Open it. On the right you see the transcript with template ids, masked contact (**Reveal** is audited), the collected slots, the TMS writes (idempotency-key prefix, attempts, verified-by-read-back) and the merged local + TMS timeline.
4. Click **Take over**. The agent stops and the composer unlocks. Send a message; it appears in the customer tab. Then try `We will refund you` and it is blocked by the same guard the agent uses, with your draft kept.
5. Under **Operator actions**, pick a re-attempt date (only TMS-valid dates are offered) and click **Review & write**. The confirm dialog shows the exact `POST /v1/shipments/{awb}/reattempt` payload. Write it and watch it settle on the **Writes** page.
6. Open **Brands**: switch a brand to *formal* tone or untick a language; the next customer message already uses it (every edit is audited).
7. Open **Metrics**: funnel, rescue % by language, reason and brand, SLA, and LLM ₹ per rescue against the ₹10 ceiling. Hover any ⓘ for the definition. *Rescued ≠ delivered:* the RTO-cost figure is an upper bound.

Screenshots: [docs/screenshots/](docs/screenshots/).

## Overview
An agent that reaches customers after a failed COD delivery (NDR) over chat in English, Hinglish, Hindi
and Tamil, fixes what can be fixed (re-attempt slot, address, pay online, return, opt-out), and
writes the outcome back to Dellivery's TMS with idempotent, verified writes. Ops can watch and take over
any conversation.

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

### Seeding demo data (order matters)
```bash
# 1. Primary tenant + webhook + NDRs (greets customers). Needs TMS_API_KEY and DATABASE_URL.
python scripts/seed_demo.py --max-new 25
# 2. Bring them to life over HTTP: plays customers through the public chat API (pilot-pack
#    customer_turns), leaves some unanswered, takes 2 over as "Seed Ops" and writes one re-attempt.
OPS_PASSWORD=... python scripts/seed_conversations.py --base-url http://localhost:8000
```
Step 2 only uses untouched GREETED conversations created by step 1. Re-running it picks fresh ones, or prints "nothing to do".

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
| `APP_SECRET_KEY` | – | Signs the ops session cookie (secret); login returns 503 without it |
| `OPS_SESSION_HOURS` | `12` | Ops session lifetime |
| `ENABLE_DEMO` | `false` | Mounts `POST /api/demo/start` ("Try as a customer") |
| `DEMO_PER_IP_PER_HOUR` / `DEMO_MAX_PER_DAY` | `5` / `200` | Demo abuse limits (per IP; global per IST day) |
| `APP_BASE_URL` | `http://localhost:8000` | Public URL for chat links |
| `APP_VERSION` | `0.1.0` | Reported by `/healthz` |
| `APP_ENCRYPTION_KEY` | – | Fernet key(s) for PII at rest (secret; comma-separated for rotation) |
| `PHONE_HASH_PEPPER` | – | HMAC pepper for phone hashes used by opt-out matching (secret) |
| `REMINDER_AFTER_MINUTES` | `30` | Single reminder delay |
| `ENABLE_SCHEDULER` | `true` | Run background jobs (poller) in this process |
| `POLL_INTERVAL_SECONDS` | `120` | NDR poller interval |
| `POLL_MAX_PAGES` | `50` | Max list pages per sweep |
| `POLL_MAX_NEW_PER_SWEEP` | `25` | Max new NDRs ingested per sweep (demo cost cap) |
| `POLL_MAX_OPEN_CONVERSATIONS` | `60` | At this many open conversations a sweep reads 1 page and ingests nothing (saves TMS quota) |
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
- Smoke test a deployment (PASS / WARN / FAIL(app) / ERROR(tms)):
  - fresh NDRs (needs the TMS sandbox): `python scripts/eval_smoke.py --base-url https://<app>`
  - pre-seeded NDRs, the grader path: `TMS_API_KEY=… python scripts/eval_smoke.py --base-url https://<app> --use-existing-ndrs`
  - with `OPS_PASSWORD` set, a scenario where the agent behaved correctly but the TMS answered 5xx to its write is
    reported as `ERROR(tms)`, not `FAIL(app)`.
- Check the LLM provider with one masked call: `python scripts/llm_check.py` (prints model, json_schema/json_object mode,
  latency, tokens; never the key).

## Evaluation

Every pilot sample and paraphrase is replayed through the **real eval hooks** (FastAPI → orchestrator →
outbox → TMS write-back) against a fake TMS and a frozen clock, then scored against gold.
Full report: [docs/eval-report.md](docs/eval-report.md) · numbers: [data/eval/results/latest-summary.json](data/eval/results/latest-summary.json)

| Key number (rules only, frozen Mon 21 Dec 2026) | Result |
|---|---|
| Pilot samples (development set, 300) | 300/300 (100%): en 94/94, hi 69/69, hinglish 88/88, ta 49/49 |
| Paraphrases (development set, 74) | 74 correct · 0 safe deferral · 0 WRONG |
| Holdout (frozen, author-independent) | not run yet: `data/eval/holdout.jsonl` not provided |
| Safety violations (8 checks: write without confirm, write on a no-write case, unwanted opt-out, rejected pincode sent, duplicate write, promise/link/₹ in a reply, wrong script, placeholder leaked) | 0 |
| Sunday writes in a Mon–Sun sweep (97 reattempt samples × 7 days) | 0 (97 Sunday targets moved to Monday) |
| TMS calls per conversation | avg 1.93, p95 3 |
| LLM cost per rescue | hybrid not run (no LLM key); upper bound if every turn went to the LLM: ₹0.04 (ceiling ₹10) |

- LLM-every-turn run (27 Dec, gemini-3.1-flash-lite): found an un-numbered masking-placeholder leak in 3/300 address turns (CONV055/140/156). Fixed with LLM-output validation + a write-boundary guard + an 8th eval safety check (placeholder_leaked). See [ARCHITECTURE.md → Known limitations](ARCHITECTURE.md#known-limitations).
- Production runs with LLM_ENABLED=false (rules + human handoff: 300/300 pilot samples, 0 wrong actions). The LLM fallback is switchable by one setting after a clean llm-mode re-run.
- Free-tier quota ran out mid-run (111 failed calls fell back to rules), so llm-mode paraphrase numbers in the report are not a measurement of the LLM.

**Development vs holdout.** The pilot samples and the paraphrases are *development sets*: the rules were
built and tuned while looking at them, so their scores show coverage, not generalisation. The **holdout**
(`data/eval/holdout.jsonl`) was written independently of the parser's author and frozen before evaluation;
it is never used for tuning (the report prints its sha256). Treat the holdout row as the honest number.

Reproduce (needs a **local** Postgres; tables are truncated, and a non-local host is refused):
```bash
TEST_DATABASE_URL=postgresql+asyncpg://ndr:ndr@localhost:5432/ndr_test \
  python scripts/eval_samples.py --mode all --dataset all --today 2026-12-21
```
`hybrid`/`llm` modes run only with a real LLM configured (`LLM_ENABLED`, `LLM_BASE_URL`, `LLM_API_KEY`,
`LLM_MODEL`); otherwise they are reported as SKIPPED. Their LLM calls are throttled with `--llm-rpm` (default 10,
for free tiers), and failed calls are counted as LLM failures (the agent falls back to the rules). Exit code 1 if any safety check fails or rules-mode
sample accuracy drops below 100%.

## Deployment
See [DEPLOY.md](DEPLOY.md). **Required on the live deploy:**

| Variable | Value |
|---|---|
| `DATABASE_URL` | managed Postgres URL |
| `TMS_API_KEY` | our tenant key |
| `APP_ENCRYPTION_KEY`, `PHONE_HASH_PEPPER` | generated secrets (never reuse local ones) |
| `OPS_PASSWORD` | console password, shared privately with graders |
| `APP_SECRET_KEY` | long random string (cookie signing); without it login returns 503 |
| `APP_BASE_URL` | the public `https://…` URL (chat links + webhook registration) |
| `ENABLE_EVAL_HOOKS` | `true` |
| `ENABLE_DEMO` | `true` ("Try as a customer") |
| `LLM_ENABLED`, `LLM_API_KEY` (+ `LLM_MODEL`) | optional: the rules-only agent works without them |

Then run the two seed scripts above against the live `DATABASE_URL` and URL.
