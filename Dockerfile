# syntax=docker/dockerfile:1.7

FROM node:22-alpine AS frontend
WORKDIR /build/frontend
COPY --from=frontend_src package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --from=frontend_src . ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /uvx /bin/
COPY pyproject.toml uv.lock README.md* ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY scripts ./scripts
COPY docker/entrypoint.sh /app/docker/entrypoint.sh
COPY --from=frontend /build/frontend/dist /app/frontend/dist

RUN uv sync --frozen --no-dev \
    && mkdir -p /app/data/news-assets \
    && sed -i 's/\r$//' /app/docker/entrypoint.sh \
    && chmod +x /app/docker/entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/app/docker/entrypoint.sh"]
