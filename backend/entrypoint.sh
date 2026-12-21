#!/bin/sh
# Container start: apply migrations, then replace this shell with uvicorn (exec = proper signals).
set -e
alembic upgrade head
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
