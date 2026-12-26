# Requirements checklist

Status as of 26 Dec 2026. Live app: https://acciofde-production-06483ba5.up.railway.app.
Legend: **done** · **partial** (works, with a stated gap) · **missing**.

| # | Requirement | Status | Code evidence | Test evidence | Live evidence | Note |
|---|---|---|---|---|---|---|
| 1 | Architecture: webhook/poll → orchestrator → channel → write-back → console | done | `ingestion/webhook.py:tms_webhook`, `ingestion/poller.py:poll_all_tenants`, `agent/orchestrator.py:handle`, `writeback/executor.py:execute_write`, `api/console.py` | `tests/writeback/test_chaos_end_to_end.py`, `tests/api/test_eval_golden_e2e.py` | `/api/ops/scheduler` (jobs running) | Diagram + module map in ARCHITECTURE.md |
| 2 | Exact test hooks + env flag | done | `api/eval.py:start_conversation`, `send_message`; mounted only if `ENABLE_EVAL_HOOKS` (`main.py`) | `tests/api/test_eval_hooks.py`, `tests/test_eval_flag.py`, `tests/api/test_eval_primary_key.py` | `POST /api/eval/conversations` | Synchronous through write-back (`EVAL_SYNC_BUDGET_S`) |
| 3 | M1 discovery note ≤ 2 pages (users, process, RTO & re-attempt metrics, scope, risks) | done | `docs/discovery.md` (~1,000 words) | `tests/docs/test_discovery.py` | — | Adds "Findings during build" (26 Dec TMS outage) |
| 4 | M2 TMS client: retries/backoff, rate limit, pagination, idempotent writes | done | `tms/client.py:TMSClient`, `tms/ratelimit.py:SlidingWindowLimiter`, `writeback/executor.py:backoff_s` | `tests/tms/test_backoff.py`, `test_ratelimit.py`, `test_idempotency.py`, `test_chaos.py`, `test_client_reads.py` | `/api/ops/scheduler` `tms_calls_per_min` | Same key on every retry; read-back verify |
| 5 | M3 agent: per-reason conversation, customer's language/script, slot, address + pincode check + landmark, prepaid, confirm back, one reminder, polite close on refusal/abuse | done | `agent/core.py:step` (`_opening_id`, `_reschedule`, `_address`, `_confirm`), `agent/nlu_rules.py:parse`, `agent/jobs.py:send_reminders` | `tests/agent/test_core_flows.py`, `test_golden_samples.py` (300/300), `test_paraphrases.py`, `test_weekdays.py`, `test_time_slots.py` | `/` → Start chat | Weekdays + clock times added; same-day passed slot re-asked |
| 6 | M4 write-back + per-shipment timeline | done | `writeback/outbox.py:enqueue_write`, `writeback/verify.py:effect_present`, `timeline/events.py:record_event`, `get_timeline` | `tests/writeback/*`, `tests/timeline/test_events.py` | `/api/ops/writes`, `/api/shipments/{awb}/timeline` | Append-only (DB trigger) |
| 7 | M5 console: live list + filters, conversation view, takeover, metrics (contacted, resolved, rescued %, time to resolve) | done | `api/console.py` (`/conversations`, `/takeover`, `/metrics`), `frontend/src/console/*` | `tests/console/test_conversations_list.py`, `test_takeover.py`, `test_metrics.py`; `frontend/src/__tests__/inbox,conversation,metrics` | `/console` | Hourly chart zero-fills quiet hours |
| 8 | M6 safety: PII masked in prompts and logs, no refunds/discounts, STOP | done | `safety/pii.py:tokenize`, `mask_for_storage`, `safety/guard.py:check_outbound`, `lexicon.OPT_OUT_*` | `tests/safety/test_pii.py`, `test_guard.py`, `tests/agent/test_nlu_rules.py` (STOP substring trap) | operator `We will refund you` → 422 | Eval safety gates: 0 violations |
| 9 | G1 eval harness + ₹ cost per rescue | partial | `evaluation/runner.py`, `scoring.py`, `report.py`, `scripts/eval_samples.py`, `scripts/llm_check.py` | `tests/evaluation/*` | `docs/eval-report.md` | ₹/rescue is an **estimate** (no LLM key configured): hybrid measured run pending a key |
| 10 | G2 per-brand tone / allowed actions / languages: change behaviour, viewable/editable | done | `templates.FORMAL` + `render(tone=)`, `core` allowed_actions checks, `language.brand_language`, `api/brands.py:update_brand` | `tests/agent/test_brand_behaviour.py`, `test_templates.py`, `tests/console/test_brands.py`, `frontend/src/__tests__/brands.test.tsx` | `/console/brands` | Audited in `brand_config_changes` (migration 0008) |
| 11 | Bonus: voice, pincode serviceability, Tamil/Hindi script | partial | serviceability: `CheckPincode` in `core._address` + orchestrator; script: `agent/language.py:detect_language` | `tests/agent/test_core_flows.py` (unserviceable), `test_language.py` | Tamil/Hindi chats in `/` | Voice not built |
| 12 | Engineering: deploy, README, ARCHITECTURE, tests | done | `Dockerfile`, `DEPLOY.md`, `README.md`, `ARCHITECTURE.md` | full backend suite + frontend tests | Railway deploy, `/healthz` | Live smoke writes blocked by the TMS outage (ERROR(tms), not app) |

**Counts:** 10 done · 2 partial · 0 missing.

**Still partial, and why**
- **G1 cost:** measured ₹/rescue needs an LLM key (`LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL`). Then run
  `python scripts/llm_check.py` and `python scripts/eval_samples.py --mode hybrid --dataset paraphrases --today 2026-12-21 --llm-rpm 10`.
- **Bonus voice:** out of scope for the time available.
