"""Shared FastAPI dependencies for the agent runtime."""

from fastapi import Request

from app.agent.orchestrator import Runtime


def get_runtime(request: Request) -> Runtime:
    """The process-wide Runtime built in the app lifespan; tests override this dependency."""
    return request.app.state.runtime
