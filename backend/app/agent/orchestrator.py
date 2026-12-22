"""Imperative shell around core.step(): load + lock the conversation, run the LLM fallback when the
rules are uncertain, execute commands (send, CheckPincode, outbox write, hand-off), persist.

TODO(M4B): implement per PLAN.md §5 M4. The decision logic already lives in core.py (Module 4A).
"""
