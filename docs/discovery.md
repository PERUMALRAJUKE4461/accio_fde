# Discovery note: Dellivery NDR rescue pilot (DRAFT)

Tags: (fact: brief) · (fact: call) kick-off · (data) `docs/pack-analysis.md` · (probe) `docs/tms-observations.md` · (assumption)

## 1. Context & problem
About 18% of COD shipments fail the first attempt (fact: brief). A 40-person desk calls customers from a spreadsheet and reaches ~35%, usually after the courier has marked the shipment for return (fact: brief). RTO runs at 31% and each one costs the brand ₹150–200 in two-way freight (fact: brief). At 2,000 NDRs/day (data), moving RTO from 31% to 24% avoids 140 RTOs/day, i.e. ₹21,000–28,000/day; each percentage point is worth ₹3,000–4,000/day (data).

## 2. Users & jobs-to-be-done
| User | Needs from the pilot |
|---|---|
| Ritu, ops head | Fewer RTOs; one screen with every conversation, rescues, ₹ per rescue (≤ ₹10) |
| Fatima + NDR desk agents | See every chat, take over any of them; get no-reply and angry cases, not routine ones |
| Karan, TMS | No double re-attempts (Idempotency-Key), respect 30 req/min, don't break the sandbox |
| Brand managers | No promises (refunds, discounts, free delivery); brand-appropriate tone and allowed actions |
| End customers | Quick fix in their language and script; STOP means stop |
| Legal | No phone numbers/addresses in third-party AI logs; opt-out honoured permanently |

## 3. Today's process
1. The courier attempts delivery and fails → an NDR appears in the TMS.
2. NDRs are exported to a spreadsheet for 40 agents.
3. An agent calls; ~65% are never reached (fact: brief).
4. Often the courier has already marked RTO, so rescue is impossible.
5. Outcomes are keyed into the TMS by hand; a vendor retry once double-booked a courier (fact: call).

Failure points: latency, coverage, language, re-keying errors.

## 4. Success metrics
| Metric | Formula | Baseline | 4-week target | Source | Owner |
|---|---|---|---|---|---|
| RTO rate | RTOs / NDRs (pilot brands) | 31% | < 24% | TMS | Ritu |
| Re-attempt success | delivered on re-attempt / re-attempts scheduled | n/a | > 70% | TMS | Ritu |
| Median time-to-resolve | median(resolved_at − NDR attempted_at) | hours (assumption) | < 2 h | app DB | Eng |
| Contact rate ≤ 30 min | NDRs with first message ≤ 30 min / NDRs | ~35% reached at all | ≥ 95% | app DB | Eng |
| Rescue rate | NDRs ending in reattempt/address/prepaid / NDRs contacted | n/a | track | app DB | Ritu |
| Opt-out rate | opt-outs / conversations | n/a | < 2% (assumption) | app DB | Legal |
| Wrong-action rate | wrong TMS writes / audited writes (weekly human audit of 50) | n/a | < 1% | audit | Fatima |
| Cost per rescue | (LLM ₹ + infra ₹) / rescued shipments | n/a | ≤ ₹10 | app DB | Ritu |

## 5. Scope / non-scope
| In (pilot) | Out (v1) |
|---|---|
| All 5 reason codes, remark-specific openings | Real WhatsApp BSP + template approval |
| EN, Hinglish, Hindi and Tamil script/Tanglish | Voice calls (bonus only) |
| Web WhatsApp-style chat link | Refunds, discounts, free delivery |
| 5 write-backs: reattempt, address, prepaid, RTO, opt-out | Payment link generation (the TMS sends it) |
| Exactly one reminder, then the desk | Multi-instance scaling (single instance, in-process limiter) |
| Human takeover, ops console, metrics | |

## 6. Key findings & contradictions
- **30-min SLA vs 30 req/min.** A day's ~2,700 TMS calls need ~89 min of quota (data, with stated assumptions); a day's write-backs alone need ~57 min if NDRs arrive together. Messaging the customer needs no TMS call, so the *contact* SLA holds; the *write-back* is quota-bound. ⇒ interactive writes first, light polling, ask for a higher limit.
- **Webhook drops events** (fact: call) ⇒ polling primary; dedupe on NDR id.
- **"Never ordered"**: maybe a relative did (fact: call). One gentle check, then RTO; never argue.
- **No reply ≠ RTO.** One reminder, then Ritu's team (fact: call); 21/300 samples expect this (data).
- **STOP is not a substring.** "…stop wasting my time" is abuse → polite close, while "stop bhejna band karo" is opt-out (data).
- **31% of NDRs have no preferred language** (613/2,000, data) ⇒ city default for the opening, then follow the customer's script.
- **Half of NDRs are on attempt 2** (1,015/2,000, data) ⇒ a wrong reschedule burns the last attempt.
- **Probe surprises (probe, 22 Dec):** same key + *different* payload returns 200 with the **original** schedule, with no error; replays carry no signal. Reattempt **after RTO succeeds**; only opt-out blocks writes (409). No key ⇒ double booking. 5xx ≈ 4%. 429 from request #31, Retry-After ≈ 59 s.

## 7. Risks & mitigations
| Risk | Mitigation | Detection |
|---|---|---|
| Wrong/double reschedule | Validator (IST window, no Sunday) + confirm-back + intent-derived Idempotency-Key, verify via shipment timeline | Timeline audit; duplicate-write alert |
| PII to the LLM | Rules-first parser; masking before LLM calls | Log scan for phone/pincode patterns |
| False promises | Output guard on refund/discount words; templated confirmations | Guard-hit counter; audit sample |
| Language misdetection | Unicode-script check + per-turn re-detect; confirm-back in that language | Desk takeovers tagged "language" |
| TMS outage / lost responses | Outbox + retries with the same key; read-after-write verify | Outbox age, failed-write count |
| Rate-limit starvation | Per-key limiter; interactive writes ahead of the poller | 429 count, queue latency |
| Distrust of an unknown chat link | Brand name + AWB + item in the opening; no payment asks in chat | Reply rate by brand |
| Cost overrun (> ₹10) | Small model, rules first, cost logged per message | Console cost-per-rescue tile |
| TMS accepts a reattempt after RTO; ignores a changed payload under a reused key | Agent state machine blocks post-RTO writes; client compares returned state with request | Client raises on mismatch; timeline audit |

## 8. Open questions
- **Ritu:** Allowed actions per brand (is prepaid always offered)? Desk hours for hand-offs? Is ≤ ₹10 all-in or LLM-only?
- **Karan:** Higher rate limit or a second key? Should the TMS reject reattempts after RTO (it accepts them today)? Webhook retry policy and signing?
- **Fatima:** Ops contact for abusive customers? Hand over after how many off-topic turns?
- **Legal:** Is masked text acceptable in LLM logs? Retention period for chats? Must opt-out apply across brands?
