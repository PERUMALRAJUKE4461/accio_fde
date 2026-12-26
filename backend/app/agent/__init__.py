"""Conversation agent (PLAN.md §5 M4). LLM understands and phrases; code decides and acts.

Functional core, imperative shell. `step(ctx, conv, event, today) -> StepResult(conv, commands)`
is a pure reducer. The shell executes commands (send a reply, check a pincode with the TMS, queue
a TMS write, hand off to ops) and feeds results back as events. The LLM (Module 4B) only produces
an NLU result that enters the core as data; it never decides actions.

Modules (all pure: no DB, HTTP, LLM, clock or randomness):
- types.py      context, ConvState, events in, commands out
- normalize.py  matching vs. extraction views of a message
- lexicon.py    multilingual phrase data (en / hinglish / hi / ta)
- language.py   per-message language + opening language
- nlu_rules.py  deterministic parser -> NLUResult (may say "uncertain", never confidently wrong)
- templates.py  every reply, 4 languages, no promise words
- dates.py      re-attempt window rules (today..+3 IST, no Sunday)
- core.py       the reducer
Shell (impure): orchestrator.py (lock, load, NLU incl. the LLM fallback in nlu.py, step, execute
commands, persist) and jobs.py (openings, reminders).
"""
