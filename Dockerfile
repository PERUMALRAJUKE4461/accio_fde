# ---- Stage 1: build the React SPA to static files ----
FROM node:22-alpine AS web
WORKDIR /web
# Copy manifests first so `npm ci` is cached unless dependencies change.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- Stage 2: Python runtime (no Node, no build tools) ----
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FRONTEND_DIST_DIR=/app/static \
    PORT=8000
WORKDIR /app

COPY backend/requirements.txt ./
RUN pip install -r requirements.txt

COPY backend/ ./
COPY --from=web /web/dist ./static

# Run as an unprivileged user: a compromised process can't modify the image's files.
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app

EXPOSE 8000
# `sh` explicitly, so a missing exec bit (e.g. files edited on Windows) can't break startup.
CMD ["sh", "/app/entrypoint.sh"]
