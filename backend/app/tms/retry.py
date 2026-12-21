"""Retry/backoff policy: 5xx/timeouts with jittered backoff, 429 honours Retry-After, never retry other 4xx.

TODO(M2): implement per PLAN.md §5 M2. No business logic in Module 0.
"""
