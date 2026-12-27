# Architecture

> Design source of truth: PLAN.md §3–§5. This file describes what is built.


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
| `app/api` + `frontend/` | Eval hooks + customer chat (M7), ops console + metrics (M8) | M7 / M8 |
| `app/evaluation`, `scripts/eval_*.py` | Offline eval harness, live smoke, ₹ per rescue | M9 |
| `app/api/brands.py`, `brand_configs` | Per-brand tone / actions / languages, console editor | M10 |
| `app/clock.py`, `Dockerfile`, `DEPLOY.md` | Injectable IST clock; deploy skeleton | M0 |
| `docs/discovery.md` | Discovery note (≤ 2 pages) | M1 |

Bonus (M11): **pincode serviceability** (the agent checks a new pincode with the TMS before confirming,
`CheckPincode` command) and **Tamil/Devanagari script** replies (language + script detection per message).
Voice is not built.

## TMS integration (M2)

**Per-key client.** `TMSClientFactory` keeps one shared httpx pool and one `TMSClient` + limiter per API key (keyed by a SHA-256 fingerprint; raw keys are never stored or logged). Eval requests use the grader's key, never ours.

**Rate limiting.** A sliding window (deque of send times) admits at most **28 requests in any rolling 60 s**: the TMS limit of 30 minus a 2-request safety margin for clock skew. A token bucket was rejected because a bucket of capacity B admits 30 + B in the first minute, which means 429s. Background work (the poller) may fill only 20 slots, so **8 are always reserved for live conversations**. A server 429 calls `penalize(Retry-After)`, which pauses every caller on that key.

**Retry.** 5xx, timeouts and transport errors are retried up to 5 times with full-jitter backoff (0.5 s base, 8 s cap), which avoids synchronized retry waves. A 429 waits for its Retry-After without using up an attempt. All other 4xx errors raise immediately. Every call has a **20 s total budget** (overridable per call), because the eval endpoint is synchronous.

**Idempotency.** `key = "ndr-" + sha256(tenant-fingerprint | awb | action | canonical payload)[:40]`. The key identifies the business intent, so it is identical across retries and restarts. Writes cannot be called without one.

**Ambiguous writes.** If a write was sent and we never learned its outcome (lost response, or a 5xx after sending), the client raises `TMSUnavailable(ambiguous=True)`. The outbox (M5) must verify via `GET /v1/shipments/{awb}` before doing anything else. The chaos test runs 100 seeds with 30% failures and 30% lost responses and books zero duplicates. Using a fresh key per attempt double-books (negative control).

**Pagination drift.** Paging `status=open` while closing NDRs skips items. The poller therefore pages **unfiltered** and relies on an idempotent upsert.

## Data model & ingestion (M3)

**Tables.** `tenants` (one per TMS key; the key is stored as a SHA-256 hash plus ciphertext), `brand_configs` (10 pilot brands, seeded by the migration), `ndr_events`, `conversations`, `messages`, `tms_writes` (the outbox, used in M5), `shipment_events` (the timeline) and `customer_optouts`. Enum-like columns are strings validated in Python, because Postgres ENUMs are slow to migrate.

**Constraints over app checks.** `UNIQUE(tenant_id, tms_ndr_id)` with `INSERT … ON CONFLICT DO NOTHING` dedupes NDRs even when the webhook and the poller deliver the same NDR at the same moment. A partial unique index allows only one *open* conversation per NDR. A SELECT-then-INSERT check in code would race; the database cannot.

**Webhook + poll.** The webhook gives low latency; it answers 202 and leaves the NDR to the poller when it can't complete. The poller is the safety net: it pages `status=open` to save quota. Closing NDRs during a sweep can make it skip some, but a skipped NDR is still open, so the next sweep ingests it. The cost is at most one extra poll interval of latency. New NDRs per sweep are capped (`POLL_MAX_NEW_PER_SWEEP`), so the demo doesn't open 2,000 conversations.

**Eval tenants are never polled** (`poll_enabled=false`, also enforced in code). Polling a grader's tenant would message their 2,000 sandbox customers and use up their rate limit.

**Timeline.** `shipment_events` is append-only: a DB trigger rejects UPDATE and DELETE, so the audit trail can't be edited, even by our own bugs. Event data is PII-masked.

**PII at rest.** Name, phone, address line and the raw NDR are Fernet-encrypted (MultiFernet supports key rotation). Opt-outs match on HMAC(pepper, normalised phone), so "STOP" covers the customer across shipments without storing their number in clear.

**Scheduler.** Each job runs in-process, and each tick first takes `pg_try_advisory_lock(hashtext(job))`. If 2 replicas or 2 workers are running, each tick still runs once.

## Agent core (M4A)

**Functional core, imperative shell.** `step(ctx, conv, event, today) -> (conv', commands)` is a pure reducer in `backend/app/agent/core.py`: no DB, HTTP, LLM, clock or randomness. Events in: `Start`, `CustomerMessage(text, nlu?)`, `PincodeChecked`, `WriteSucceeded`, `WriteFailed(ambiguous?)`, `ReminderDue`, `OperatorTakeover/Handback`. Commands out: `SendReply(template, params, lang)`, `CheckPincode`, `QueueWrite(action, payload)`, `HandOff(reason)`, `RecordEvent`, `RecordOptOut`. The shell (M4B) executes commands and feeds results back as events. Every transition is therefore a table-testable "given state + event, expect state + commands", and all 300 pilot conversations replay in under a second.

**Intent priority** (first match wins): opt-out → abuse → promise ask → yes/no (only while confirming) → not ordered → refuse → prepaid → address → reschedule → off-topic → unclear. Safety-relevant intents go first, so a message that is both abusive and contains a date is closed politely, never rescheduled. "Not ordered" is checked before "refuse" because both contain "cancel".

**Rules may be unsure, never confidently wrong.** The lexicon parser marks a result `certain` only on an explicit, unambiguous hit (one date phrase + one slot, a known address preface, an exact opt-out phrase). Otherwise it returns `uncertain` and M4B asks the LLM. Rules-only results: 300/300 pilot samples correct; on 51 unseen paraphrases, 38 confident and correct, 13 deferred, 0 confidently wrong.

**Traps.** STOP: opt-out only when the whole message is "stop" or an explicit phrase, so "stop wasting my time" is abuse. Dates: phrases match longest first, and each match is blanked so "tomorrow" can't re-match inside "day after tomorrow" (same for நாளை மறுநாள்). Sunday: a Sunday inside the window is moved to Monday and *confirmed*, never written silently; out-of-window requests list the valid dates. Pincodes: phones are removed first; a 5- or 7-digit number after a pincode word or at the end is rejected, never sent to the TMS, and a pincode-only correction keeps line1 and landmark from the earlier turn.

**No-promise templates.** Every reply is a template in en, Hinglish, hi and ta; none contains a promise word (refund, discount, free, off, छूट, இலவசம்…). `no_promise` declines without naming the thing asked for, so M6's outbound guard can block those words with zero exceptions. A write happens only after an explicit "yes", and the "Done!" reply is sent only after the TMS write succeeds.

## Write-back (M5)

**Outbox.** The conversation handler never calls the TMS. It inserts a `tms_writes` row in the same transaction that moves the conversation to WRITING. Both commit or neither does. The idempotency key is computed once from (tenant scope, AWB, action, whitelisted payload) and stored. Payloads hold no timestamps, so a duplicate "yes" returns the existing row. `payload` is masked for the console; the real one is encrypted in `payload_enc`.

**Claim, then call.** `execute_write` claims a row in a short transaction (`FOR UPDATE SKIP LOCKED`, pending → in_flight, `claimed_at`) and commits before any HTTP call. No lock or transaction spans the network; the in_flight status is a lease that survives crashes.

**Per-AWB order.** A row is claimable only if no other write for its AWB is in flight and no older one (by `seq`) is pending. The check runs under `pg_advisory_xact_lock(tenant:awb)`, so an address update lands before the reattempt that depends on it.

**Lost responses.** A timeout or 5xx after sending is ambiguous. The executor reads `GET /v1/shipments/{awb}` for the effect: our date and slot in a REATTEMPT_SCHEDULED entry, the new address, PREPAID_*, RTO_*, or `opted_out`. If the effect is present the row becomes `verified`; if not, it is resent later with the same key. A 422, a 409 or an expired date fails at once. Backoff runs from 30 s up to 30 min; after 8 attempts the write is `abandoned` and the conversation goes to HUMAN (`handed_to_ops`).

**Crash recovery.** `outbox_retry` runs every 30 s. It returns in_flight rows older than 2 min to pending and resends them with the stored key. A negative-control test shows a key generated at send time double-books.

**Local-first opt-out.** `customer_optouts` commits with the outbox row, so suppression holds while the TMS is down.

**Proof.** The chaos test runs 100 seeds with 25% failures before commit, 25% responses lost after commit and 10% crashes after send. Result: 0 duplicates, 0 local/TMS mismatches, nothing left in_flight, one settlement callback per terminal write.

## Conversation runtime (M4B)
**Shell vs core.** `agent/core.step()` is pure: state + event → new state + commands. The shell
(`agent/orchestrator.handle`) loads state, runs NLU, calls `step`, executes the commands (store
message, timeline event, outbox write, pincode check) and feeds results back until nothing follows
(max 10 steps, then hand-off). Each step's DB effects commit in one short transaction; network calls
happen after it.

**One writer per conversation.** `handle` takes a session-level `pg_advisory_lock` on the
conversation id (dedicated connection, released in `finally`), so two concurrent "Yes" messages,
a job and a write-settlement callback are serialised. A ContextVar stops the callback re-entering a
conversation the same task already holds.

**The LLM only interprets.** It returns structured NLU on masked text. It never writes
customer-facing text and never triggers a TMS write without the confirm step. Rules run first;
the LLM is called only when they are uncertain, the budget allows and `LLM_ENABLED`.

| Situation | Result |
|---|---|
| rules certain | rules (no LLM call) |
| LLM down / over budget / invalid JSON | rules result |
| LLM confidence < 0.6 | unclear (core re-asks, then hands off) |
| LLM says opt-out, rules don't | ask "reply STOP to confirm" |
| field in both, values differ | field cleared → core asks for it |
| LLM pincode not in the original text | dropped |

**PII.** Before the LLM call, names, phones, emails, AWBs and digit runs become tokens
(`[PIN_1]`, `[PHONE_1]`…) and are restored afterwards. Limit: street and landmark words are not
recognisable as PII, so they reach the LLM as typed. Stored `text_masked` also replaces known
address spans; the plaintext lives only Fernet-encrypted.

**Guard.** Every outbound reply is rendered from a template, then checked for promise words,
URLs, money amounts and unknown phone numbers. A failure sends `handoff_ops` instead and logs
`guard_triggered`.

**Sync budget.** Eval and chat requests answer within `EVAL_SYNC_BUDGET_S` (25 s). If the TMS
write isn't confirmed in time we reply `write_pending`; the outbox retry job finishes it and the
settlement callback sends the final message.

**Eval isolation.** Each grader key gets its own EVAL tenant (`poll_enabled=false`); the message
endpoint only accepts eval conversations, and the openings job skips them.

**Jobs.** `send_openings` (every 15 s, `SKIP LOCKED`) greets NEW conversations; `send_reminders`
(every 60 s) sends one reminder to customers who never replied, then hands to ops. Both send
nothing during IST quiet hours (21:00–08:00) and nothing to opted-out phones.

## Ops console & channel (M6)
**Auth.** `/api/ops/login` checks `OPS_PASSWORD` (constant-time; 10/min per IP) and sets an itsdangerous-signed `ops_session` cookie (httpOnly, SameSite=Strict, Secure on https, 12 h). `require_ops` also accepts HTTP Basic for scripts. **CSRF:** a cookie-authenticated POST must carry `X-Requested-With: dellivery-console`. A cross-site form cannot set that header, and SameSite=Strict is the second layer. `X-Operator-Name` (≤40 chars) attributes every operator event.

**Live updates without websockets.** The inbox polls `GET /conversations?updated_since=` every 3 s and merges rows by id. `updated_at` is the writing transaction's *start* time, so a long transaction can commit a row "in the past". The client therefore asks from the previous `server_time` minus 5 s. Overlap is harmless because merging is by id. The detail view polls every 2 s, and the TMS timeline is cached for 60 s so polling cannot eat the 30/min key budget.

**Takeover** is the same `handle()` path as a customer message (`OperatorTakeover` / `OperatorHandback` events under the per-conversation lock). Mode `human` silences the agent and its jobs. Handback sends nothing; the agent answers the next customer message.

**Operator messages** go through the agent's outbound guard (no refunds, discounts, links or PII). A block returns 422 with reasons and still records `guard_triggered`. Opted-out conversations return 409.

**Operator actions** reuse the agent's validation (valid dates with the Sunday rule, slot, pincode regex and serviceability) and the same outbox (`enqueue_write` → `execute_write`: stable Idempotency-Key, read-back verify). Ops cannot bypass what the agent may not do.

**Metrics** (`app/metrics/queries.py`) are plain SQL with a written definition per metric. *Rescued* = resolved with a successful re-attempt, address or prepaid write. Rescued ≠ delivered, so `est_rto_cost_avoided` is an upper bound (₹150–200 × rescued). Eval traffic is excluded by default.

**Demo entry.** `POST /api/demo/start` (behind `ENABLE_DEMO`; 5/h per IP; daily cap) creates a sandbox NDR with our key and ingests it through the normal webhook path. It returns a 503 with a friendly message if the TMS is down.

## Evaluation (M9)

**Same orchestrator, no re-implementation.** `scripts/eval_samples.py` (library: `backend/app/evaluation/`) replays
each case through the eval HTTP hooks in-process: FastAPI → `orchestrator.handle` → outbox → `execute_write` →
TMS. Only the TMS server (a fresh `FakeTMS` per case) and the clock (frozen at 10:00 IST) are fake, so a passing
case means the graders' code path produced it. No-reply cases advance the clock past the reminder delay twice and
run the real reminders job. The harness refuses non-local databases because it truncates tables between cases.

**Development vs holdout.** The pilot samples and paraphrases are development sets: the parser was tuned on
them. `data/eval/holdout.jsonl` was written independently and frozen before evaluation, is never used for tuning, and
is reported separately with its sha256. It is the generalisation number.

**Modes.** `nlu.interpret(nlu_mode=…)`: *rules* (never call the LLM), *hybrid* (production: LLM only when the
rules are unsure), *llm* (the model reads every turn; strict STOP and confirm-before-write stay deterministic).
LLM modes use only a real configured provider, never scripted answers; otherwise they are reported as SKIPPED.
Their calls are spaced to `--llm-rpm`, and failures are counted as `llm_errors` (the turn falls back to the rules)
rather than hidden in the accuracy.

**Scoring.** The predicted action comes from TMS state: exactly one write of that action, with field checks
(reattempt date incl. the Sunday → next-valid-day rule, slot, address line1/landmark/pincode exact and
normalised). No-write actions are scored from zero writes plus the agent's behaviour. Misses are named:
handoff, unresolved, multiple_writes. Single-turn paraphrases are scored correct / safe deferral / WRONG.

**Safety checks are hard gates** (exit code 1): write without a prior confirm question, write on a no-write
case, unwanted opt-out, rejected pincode sent to the TMS, duplicate write, promise/link/₹ in a reply, wrong
script for hi/ta.

**Cost.** ₹ comes from actual token usage × configured prices. If the provider is free, or no LLM ran, a
reference cost at list price (and an upper bound: every customer turn → one call) is compared with the ₹10
per-rescue ceiling.

**Limitations.** The pilot samples are templated; the paraphrases are author-written; in-process results are not
network results; LLM numbers depend on the model; rescued ≠ delivered.


## Brand configuration (G2)
`brand_configs` per brand, edited at `/console/brands` (`PUT /api/ops/brands/{brand}`, ops auth, audited in
`brand_config_changes` as operator + `{field: [before, after]}`). The orchestrator reads it on every turn, so a
change applies from the customer's next message. What each field changes:
- **tone** `friendly | formal`: `templates.FORMAL` variants for openings, confirmations, done messages,
  `abuse_close` and `no_promise` (same placeholders and test-enforced rules as the friendly set).
- **allowed_actions**: the core never offers or writes a disallowed action (COD opening without the
  pay-online offer; a disallowed reschedule/address/RTO goes to a human). `opt_out` can't be disabled.
- **languages**: a customer language the brand doesn't serve is answered in the brand's first language,
  English preferred (`language_fallback` timeline event). Applies to the opening too.
- **reminder_minutes** (5–1440) and **ops_contact** (must pass the outbound guard: valid phone or no digits).

## NLU: dates and times (rules)
Day words (`kal`, `parso`, `நாளை மறுநாள்`…), weekday names in 4 languages (`monday`, `somvar`, `सोमवार`,
`திங்கள்`) and clock times (`6 pm`, `5 ke baad`, `6 மணிக்கு மேல்`) are parsed by rules, longest phrase
first. A weekday resolves to the next date strictly after today; the same weekday as today, an hour that
could be am or pm (`6 baje`), or `kal` + a different weekday is *uncertain* and the agent asks. A slot word
beats a clock time; a contradiction is uncertain. The shell passes the IST hour, so `aaj subah` at 2 pm is
re-asked (`dates.SLOT_LAST_HOUR`).

## LLM provider
`OpenAICompatibleProvider` asks for strict `json_schema`; if the provider rejects it (4xx naming
response_format/schema, e.g. some Gemini/Groq models) it retries once with `json_object` + the schema in the
system prompt and validates with Pydantic (`prompts.NluPayload`). The working mode is cached per process.
A 429 is waited out once only if `Retry-After` fits in `LLM_TIMEOUT_S`; any failure → `LLMUnavailable` →
the rules path. `scripts/llm_check.py` makes one masked call to check a key.

## TMS outage behaviour (observed 26 Dec 2026)
The sandbox and all write endpoints returned 500 for hours. Writes stayed `pending`, marked ambiguous, in the
outbox; the retry job kept the **same Idempotency-Key** and read the shipment back before claiming success;
customers got "confirming with the courier", never a false "booked"; the job's TMS usage stayed within quota.
The demo falls back to unused open NDRs when the sandbox can't create one. `eval_smoke.py` reports such
scenarios as `ERROR(tms)`.

## Known limitations
- **Incident (llm-mode eval, 27 Dec):** the model returned an un-numbered placeholder (`line1 "Flat [NUM], …"`) that detokenize left in place, and it was written to the TMS (CONV055/140/156). Fixed with detokenize validation (any `[UPPER]` token left → LLM output invalid, rules result stands, `llm_placeholder_leak` event), a write-boundary guard (`enqueue_write` refuses, the agent hands off to ops, operator gets 422), an outbound-guard check, and an 8th eval safety check `placeholder_leaked`.
- **Unobserved TMS behaviour** (marked `Known limitation:` in code): the real webhook payload shape; event
  names for address/prepaid/RTO/opt-out writes (verification uses state fields instead); the `detail` text of
  `REATTEMPT_SCHEDULED`; error codes for 401/404 and a non-prepaid payment mode; whether writes other than
  reattempt are blocked after opt-out; other `RTO_*` states.
- **Single instance**: the TMS rate limiter and the LLM mode cache are in-process.
- **No LLM configured locally**: hybrid/llm eval modes and the measured ₹/rescue are reported as SKIPPED;
  the ₹ figure is a reference estimate.
- **Templates** in hinglish/hi/ta (and the formal tone) are author drafts marked `# REVIEW: native speaker`.
- **Same-day slot cut-offs** (`SLOT_LAST_HOUR`) are our own rule; the TMS does not enforce them.
- **Rescued ≠ delivered**: the RTO-cost-avoided figure is an upper bound.
- **Holdout** not yet run: `data/eval/holdout.jsonl` was not provided.
