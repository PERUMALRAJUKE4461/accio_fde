# CLAUDE.md — rules for Claude Code sessions in this repo

PLAN.md is the source of truth for architecture, stack and module boundaries. Read it first.

## HARD RULES
- NEVER run `git commit`, `git push`, `git add`, or create branches. The owner reviews and commits.
- Only do the task in the current prompt. Do not implement future modules; leave `TODO(Mx)` markers that name the PLAN.md module.
- The owner must defend every line in a live walkthrough: simple, explicit code over clever abstractions. Short comments explaining WHY for non-obvious decisions. No frameworks beyond the stack in PLAN.md §2.
- Never hardcode secrets. All config via env vars (`backend/app/config.py`), documented in `.env.example`. Never print real keys in logs (use `SecretStr`).
- Business-date logic uses `ZoneInfo("Asia/Kolkata")` via `app.clock` (never `datetime.now()` / `date.today()` directly). DB timestamps are UTC `timestamptz`.
- Never copy customer PII from the pilot pack (`reference/`) into logs, fixtures or tests beyond what is already in the pack files.

## Core principle
**The LLM understands and phrases; deterministic code decides and acts.** The LLM returns a typed Extraction and never calls the TMS. Python validates, writes with a stable Idempotency-Key, and confirms from validated, TMS-verified data.

## Data traps (PLAN.md §1b): each one is a likely hidden test
1. **STOP substring trap:** "...stop wasting my time" (abuse) is close_politely, NOT opt-out. Opt-out = the whole message is `STOP` (trimmed, any case) or an explicit opt-out phrase (`stop messaging`, `bhejna band karo`, `message mat karo`, `unsubscribe`, `संदेश मत भेजो`, `மெசேஜ் அனுப்பாதீர்கள்`…).
2. **Substring date trap:** "day after tomorrow" ⊃ "tomorrow"; "நாளை மறுநாள்" ⊃ "நாளை". Match the longest phrase first.
3. **Sunday trap:** "parso" on Fri 25 Dec = Sun 27 Dec → TMS rejects. Offer Monday if still within today+3 (IST). Freeze the clock in tests.
4. **Numbers that aren't pincodes:** Sector 21, House 14, Flat 302, B-17, 10-digit phones. Pincode = `\b[1-9]\d{5}\b`. A 5-digit token after pincode/pin/पिनकोड/பின்கோடு or at the end → invalid → ask again. Never send `must_reject_pincode` values to the TMS.
5. **Correction turn carries only the pincode** ("Sorry, 411021 hai") → keep line1 + landmark from the earlier turn.
6. **Landmark markers in 4 languages:** `near X`, `landmark X`, `X ke paas`, `X के पास`, `X அருகில்`. line1 excludes landmark, pincode and the preface; normalize (trim, collapse spaces, strip trailing commas).
7. **Abuse vs refusal vs no_promise:** none / RTO / none-but-continue. Abuse never triggers RTO.
Also: retries must reuse the same Idempotency-Key (TMS loses responses to successful writes); verify via `GET /v1/shipments/{awb}`. Eval message endpoint is synchronous through write-back. Reply in the customer's language AND script.

## Tests
Tests live in backend/tests/<module>/; when a prompt says tests/<x>, use backend/tests/<x>.
`pytest` from the repo root finds them via `testpaths`/`pythonpath` in the root `pyproject.toml` (no pytest.ini).
One pytest session per TEST_DATABASE_URL: DB tests truncate shared tables, so conftest takes an advisory lock and a second concurrent session fails fast. Never run DB tests in parallel or in the background alongside another run.

## Commands (run from repo root unless noted)
```bash
python -m venv .venv && .venv/Scripts/activate        # Windows; use .venv/bin/activate on Linux/macOS
pip install -r backend/requirements-dev.txt
ruff check . && ruff format --check backend
pytest -q                                              # RUN_DB_TESTS=1 to include real-DB tests
docker compose up -d db                                # local Postgres 16
cd backend && alembic upgrade head                     # migrate
cd backend && alembic revision --autogenerate -m "msg" # new migration (review it!)
cd backend && uvicorn app.main:app --reload            # API on :8000
cd frontend && npm install && npm run dev              # UI on :5173, proxies /api → :8000
docker compose up --build                              # full stack on :8000
```
