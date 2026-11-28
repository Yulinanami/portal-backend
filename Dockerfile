# syntax=docker/dockerfile:1.7

FROM node:22-alpine AS frontend
WORKDIR /build/frontend
ARG NPM_REGISTRY=https://registry.npmmirror.com
COPY --from=frontend_src package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm config set registry "$NPM_REGISTRY" \
    && npm ci --no-audit --no-fund
COPY --from=frontend_src . ./
RUN npm run build

FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PATH="/app/.venv/bin:$PATH" \
    UV_INDEX_URL=${PIP_INDEX_URL} \
    UV_DEFAULT_INDEX=${PIP_INDEX_URL} \
    UV_HTTP_TIMEOUT=120

WORKDIR /app

RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" uv==0.5.31
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY docker/entrypoint.sh /app/docker/entrypoint.sh
COPY --from=frontend /build/frontend/dist /app/frontend/dist

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev \
    && mkdir -p /app/data/news-assets \
    && sed -i 's/\r$//' /app/docker/entrypoint.sh \
    && chmod +x /app/docker/entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/app/docker/entrypoint.sh"]
