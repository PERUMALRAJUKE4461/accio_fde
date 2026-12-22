# Architecture

> Stub (Module 0). Source of truth: PLAN.md §3–§5. Expanded as modules land.


```
                ┌──────────────────────── Mock TMS (per-tenant key) ────────────────────────┐
                │  GET /v1/ndr (paged)   webhook ndr.created   GET /shipments   POST writes  │
                └─────▲───────────────────────┬──────────────────────▲───────────────▲──────┘
                      │ poll (per tenant)     │ push                 │ verify        │ Idempotency-Key
┌─────────────────────┴───────────────────────▼──────────────────────┴───────────────┴──────┐
│ FastAPI app (single service)                                                              │
│                                                                                           │
│  [Ingestion]  webhook handler + poller ──► ndr_events (UNIQUE ndr_id) ──► start convo     │
│                                                                                           │
│  [Orchestrator] per-conversation state machine (deterministic)                            │
│        │   ▲                                                                              │
│        ▼   │ structured JSON only                                                         │
│  [Safety in]  STOP/abuse pre-filter ─► PII tokenizer ─► [LLM extractor + replier]         │
│                                                         │                                 │
│  [Safety out] promise guard (no refund/discount) ◄──────┘ ─► de-tokenize ─► templates     │
│        │                                                                                  │
│        ├──► [Validator] date window IST, not Sunday, slot enum, pincode 6-digit + TMS check│
│        ├──► [Write-back] outbox row (stable idempotency key) ─► TMS client ─► verify      │
│        └──► [Timeline] append-only shipment_events                                        │
│                                                                                           │
│  [Channel] /chat/:token web chat (WhatsApp-style)   [Eval hooks] /api/eval/* (env flag)   │
│  [Ops console] list/filters · conversation view · takeover · metrics                      │
│  [Scheduler] poller · reminder (one) · outbox retry                                       │
└───────────────────────────────────────────────────────────────────────────────────────────┘
                                   Postgres (Neon)
```

**Core principle:** *The LLM understands and phrases; deterministic code decides and acts.*
The LLM never calls the TMS and never picks a date on its own. It returns a typed `Extraction`;
Python validates it against TMS rules, writes with a stable idempotency key, and confirms using
a template filled with validated, TMS-verified data.

## Module map
| Package | Responsibility | Plan module |
|---|---|---|
| `app/tms` | Per-key TMS client, rate limit, retry, models | M2 |
| `app/ingestion` | Webhook + poller → `ndr_events` | M3 |
| `app/agent` | State machine, hybrid NLU, validation, dates, language | M4 |
| `app/writeback`, `app/timeline` | Outbox with idempotency keys, verify, append-only events | M5 |
| `app/safety` | PII tokenizer, promise guard, opt-out | M6 |
| `app/api` + `frontend/` | Eval hooks, chat, ops console, metrics | M4 / M8 |
| `app/clock.py` | Injectable clock; all business dates in IST | M0 |

## TMS integration (M2)

**Per-key client.** `TMSClientFactory` keeps one shared httpx pool and one `TMSClient` + limiter per API key (keyed by a SHA-256 fingerprint; raw keys are never stored or logged). Eval requests use the grader's key, never ours.

**Rate limiting.** A sliding window (deque of send times) admits at most **28 requests in any rolling 60 s**: the TMS limit of 30 minus a 2-request safety margin for clock skew. A token bucket was rejected because a bucket of capacity B admits 30 + B in the first minute, which means 429s. Background work (the poller) may fill only 20 slots, so **8 are always reserved for live conversations**. A server 429 calls `penalize(Retry-After)`, which pauses every caller on that key.

**Retry.** 5xx, timeouts and transport errors are retried up to 5 times with full-jitter backoff (0.5 s base, 8 s cap), which avoids synchronized retry waves. A 429 waits for its Retry-After without using up an attempt. All other 4xx errors raise immediately. Every call has a **20 s total budget** (overridable per call), because the eval endpoint is synchronous.

**Idempotency.** `key = "ndr-" + sha256(tenant-fingerprint | awb | action | canonical payload)[:40]`. The key identifies the business intent, so it is identical across retries and restarts. Writes cannot be called without one.

**Ambiguous writes.** If a write was sent and we never learned its outcome (lost response, or a 5xx after sending), the client raises `TMSUnavailable(ambiguous=True)`. The outbox (M5) must verify via `GET /v1/shipments/{awb}` before doing anything else. The chaos test runs 100 seeds with 30% failures and 30% lost responses and books zero duplicates. Using a fresh key per attempt double-books (negative control).

**Pagination drift.** Paging `status=open` while closing NDRs skips items. The poller therefore pages **unfiltered** and relies on an idempotent upsert.
