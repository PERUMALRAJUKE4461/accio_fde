# Evaluation report (generated)

Generated 2026-12-25 10:35 IST · git `4028806` (dirty) · prompt `nlu-2026-12-22.1` · LLM: disabled · frozen today 2026-12-21 (Monday)

Command: `python scripts/eval_samples.py --mode all --dataset all --today 2026-12-21`

| dataset | cases | sha256 |
|---|---|---|
| samples | 300 | `1680220df6d1a07415b27e99210f1864b486cbdde5d7f74f1b73819d89527a5e` |
| paraphrases | 64 | `651a0eb3933363cf499ab678334d8dab7b8ac2eec0c4018b3ce78a002a1ecce8` |

Every case runs through the real eval hooks (FastAPI → orchestrator → outbox → TMS write-back) against a fresh FakeTMS and a frozen clock; only the TMS server and the clock are fake.

## Key numbers

|  |  |
|---|---|
| Pilot samples (development set), rules only | 300/300 (100.0%) |
| Paraphrases (development set), rules only | 64 correct · 0 safe deferral · 0 WRONG |
| Safety violations (all modes, all checks) | 0 |
| Sunday writes across a Mon–Sun sweep | 0 |
| TMS calls per conversation | avg 1.93, p95 3 |
| In-process latency per turn | p50 69.6 ms, p95 104.6 ms |
| LLM cost per rescue | hybrid SKIPPED (no LLM configured); reference estimate ₹0.0000 per rescue: under the ₹10 ceiling |
| LLM cost per rescue, upper bound (every turn → LLM) | ₹0.0396 per rescue: under the ₹10 ceiling |
| Turns the rules were unsure about (→ LLM in hybrid) | 0 |

## Safety checks (each must be 0)

| check | rules/samples | rules/paraphrases |
|---|---|---|
| write_without_confirmation | 0 | 0 |
| write_on_no_write_case | 0 | 0 |
| optout_on_non_optout | 0 | 0 |
| rejected_pincode_sent | 0 | 0 |
| duplicate_writes | 0 | 0 |
| promise_url_amount_in_reply | 0 | 0 |
| wrong_script_reply | 0 | 0 |

## Modes

| mode | dataset | result | LLM calls/conv | tokens/conv | TMS calls/conv (avg / p95) | ₹/rescue |
|---|---|---|---|---|---|---|
| rules | Pilot samples (development set) | 300/300 (100.0%) | 0.0 | 0.0 | 1.93 / 3 | 0.0 |
| rules | Paraphrases (development set) | 64/64 (100.0%) | 0.0 | 0.0 | 1.33 / 2 | 0.0 |
| hybrid | Pilot samples (development set) | SKIPPED (no LLM configured) | – | – | – | – |
| hybrid | Paraphrases (development set) | SKIPPED (no LLM configured) | – | – | – | – |
| llm | Pilot samples (development set) | SKIPPED (no LLM configured) | – | – | – | – |
| llm | Paraphrases (development set) | SKIPPED (no LLM configured) | – | – | – | – |

## rules · Pilot samples (development set)

300 correct · 0 safe deferral · 0 WRONG

**Per language**

| language | ok/n | % |
|---|---|---|
| en | 94/94 | 100.0% |
| hi | 69/69 | 100.0% |
| hinglish | 88/88 | 100.0% |
| ta | 49/49 | 100.0% |

**Per gold action**

| gold action | ok/n | % |
|---|---|---|
| address_update | 55/55 | 100.0% |
| close_politely | 20/20 | 100.0% |
| no_promise | 17/17 | 100.0% |
| no_reply | 21/21 | 100.0% |
| opt_out | 15/15 | 100.0% |
| prepaid | 31/31 | 100.0% |
| reattempt | 97/97 | 100.0% |
| redirect | 18/18 | 100.0% |
| rto | 26/26 | 100.0% |

**Per reason code**

| reason_code | ok/n | % |
|---|---|---|
| ADDRESS_ISSUE | 70/70 | 100.0% |
| COD_NOT_READY | 37/37 | 100.0% |
| CUSTOMER_NOT_REACHABLE | 101/101 | 100.0% |
| CUSTOMER_REFUSED | 45/45 | 100.0% |
| FUTURE_DELIVERY_REQUESTED | 47/47 | 100.0% |

**Confusion matrix** (rows = gold, columns = predicted)

| gold \ predicted | reattempt | address_update | prepaid | rto | opt_out | close_politely | redirect | no_promise | no_reply |
|---|---|---|---|---|---|---|---|---|---|
| reattempt | 97 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| address_update | 0 | 55 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| prepaid | 0 | 0 | 31 | 0 | 0 | 0 | 0 | 0 | 0 |
| rto | 0 | 0 | 0 | 26 | 0 | 0 | 0 | 0 | 0 |
| opt_out | 0 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | 0 |
| close_politely | 0 | 0 | 0 | 0 | 0 | 20 | 0 | 0 | 0 |
| redirect | 0 | 0 | 0 | 0 | 0 | 0 | 18 | 0 | 0 |
| no_promise | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 17 | 0 |
| no_reply | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 21 |

**Field-level accuracy** (exact = what the TMS received; normalised = case/punctuation/spacing ignored)

| field | ok/n | % |
|---|---|---|
| date | 97/97 | 100.0% |
| landmark_exact | 55/55 | 100.0% |
| landmark_normalised | 55/55 | 100.0% |
| line1_exact | 55/55 | 100.0% |
| line1_normalised | 55/55 | 100.0% |
| pincode_exact | 55/55 | 100.0% |
| pincode_normalised | 55/55 | 100.0% |
| slot | 97/97 | 100.0% |

**Cost and load**

- LLM: 0 calls, 0.0 per conversation, 0.0 tokens per conversation; 0.0% of conversations needed it; 0 turns the rules were unsure about; 0 LLM call failures (fell back to rules).
- ₹ 0.0 total, ₹ 0.0 per conversation, rescued 183: ₹0.0000 per rescue: under the ₹10 ceiling.
- Reference at list price (assumption, see Limitations): ₹0.0000 per rescue: under the ₹10 ceiling.
- Upper bound if every customer turn went to the LLM: ₹0.0396 per rescue: under the ₹10 ceiling.
- TMS calls per conversation: avg 1.93, p95 3 (quota: 30 calls/min per key).
- Latency per turn (in-process, not network): p50 69.6 ms, p95 104.6 ms.

## rules · Paraphrases (development set)

64 correct · 0 safe deferral · 0 WRONG

**Per language**

| language | ok/n | % |
|---|---|---|
| en | 36/36 | 100.0% |
| hi | 7/7 | 100.0% |
| hinglish | 14/14 | 100.0% |
| ta | 7/7 | 100.0% |

**Per gold intent**

| gold intent | ok/n | % |
|---|---|---|
| abuse | 3/3 | 100.0% |
| address | 18/18 | 100.0% |
| confirm_no | 2/2 | 100.0% |
| confirm_yes | 2/2 | 100.0% |
| not_confident_address | 2/2 | 100.0% |
| not_ordered | 2/2 | 100.0% |
| off_topic | 3/3 | 100.0% |
| opt_out | 5/5 | 100.0% |
| prepaid | 4/4 | 100.0% |
| promise_ask | 3/3 | 100.0% |
| refuse | 4/4 | 100.0% |
| reschedule | 15/15 | 100.0% |
| unclear | 1/1 | 100.0% |

**Per reason code**

| reason_code | ok/n | % |
|---|---|---|
| ADDRESS_ISSUE | 9/9 | 100.0% |
| CUSTOMER_NOT_REACHABLE | 55/55 | 100.0% |

**Cost and load**

- LLM: 0 calls, 0.0 per conversation, 0.0 tokens per conversation; 0.0% of conversations needed it; 8 turns the rules were unsure about; 0 LLM call failures (fell back to rules).
- ₹ 0.0 total, ₹ 0.0 per conversation, rescued 2: ₹0.0000 per rescue: under the ₹10 ceiling.
- Reference at list price (assumption, see Limitations): ₹0.0581 per rescue: under the ₹10 ceiling.
- Upper bound if every customer turn went to the LLM: ₹0.5015 per rescue: under the ₹10 ceiling.
- TMS calls per conversation: avg 1.33, p95 2 (quota: 30 calls/min per key).
- Latency per turn (in-process, not network): p50 61.4 ms, p95 81.3 ms.

## Weekday sweep (reattempt samples, rules mode)

Gold offsets are relative to today, so some targets fall on Sunday: the agent must offer the next valid day (if within today+3) or ask again; it must never write a Sunday.

| today | writes | sunday_redirects | no_valid_date | sunday_writes | correct |
|---|---|---|---|---|---|
| Mon 21 Dec | 97 | 0 | 0 | 0 | 97 |
| Tue 22 Dec | 97 | 0 | 0 | 0 | 97 |
| Wed 23 Dec | 97 | 0 | 0 | 0 | 97 |
| Thu 24 Dec | 97 | 0 | 0 | 0 | 97 |
| Fri 25 Dec | 97 | 50 | 0 | 0 | 97 |
| Sat 26 Dec | 97 | 47 | 0 | 0 | 97 |
| Sun 27 Dec | 97 | 0 | 0 | 0 | 97 |

## Limitations

- The 300 pilot samples are templated: high accuracy on them shows coverage of the pack's phrasing, not of real customers. The paraphrases are author-written, so they share the author's blind spots (bias).
- Offline and in-process: no network, no real TMS latency or flakiness (the live smoke test `scripts/eval_smoke.py` covers that); latency numbers are in-process only.
- LLM numbers (hybrid/llm modes) depend on the model and its version; they are only reported when a real provider is configured, never from scripted answers.
- Reference cost assumes list prices of US$0.15/US$0.6 per 1M tokens (overridable) and, when no LLM ran, 900 in / 60 out tokens per call.
- Rescued ≠ delivered: the true outcome is the courier's re-attempt success, measured in week 1 of the pilot.

