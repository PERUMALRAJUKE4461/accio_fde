"""LLM NLU fallback: provider protocol + OpenAI-compatible client (provider.py), cost and daily
budget (cost.py), versioned prompt + JSON schema (prompts.py).

The LLM only interprets. It returns structured NLU on masked text. It never writes
customer-facing text and never triggers a TMS write without the confirm step.
"""
