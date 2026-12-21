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
