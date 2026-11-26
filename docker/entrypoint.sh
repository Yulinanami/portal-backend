#!/bin/sh
set -eu

python - <<'PY'
import os
import socket
import time
from urllib.parse import urlsplit

def wait_tcp(host: str, port: int, label: str, attempts: int = 30) -> None:
    for _ in range(attempts):
        try:
            with socket.create_connection((host, port), timeout=2):
                return
        except OSError:
            time.sleep(1)
    raise SystemExit(f"{label} is unavailable at {host}:{port}")

db_url = os.environ.get("DATABASE_URL", "").strip()
if not db_url:
    wait_tcp(
        os.environ.get("MYSQL_HOST", "127.0.0.1"),
        int(os.environ.get("MYSQL_PORT", "3306")),
        "MySQL",
    )

redis_url = os.environ.get("REDIS_URL", "redis://redis:6379/0").strip()
if redis_url:
    parsed = urlsplit(redis_url)
    if parsed.hostname:
        wait_tcp(parsed.hostname, parsed.port or 6379, "Redis")
PY

case "${PORTAL_SERVICE:-portal}" in
  init)
    alembic upgrade head
    exec portal-cli bootstrap
    ;;
  portal)
    exec uvicorn portal.main:create_app \
      --factory \
      --host 0.0.0.0 \
      --port 8000 \
      --workers "${PORTAL_WORKERS:-2}" \
      --proxy-headers \
      --forwarded-allow-ips='*' \
      --no-access-log
    ;;
  *)
    echo "PORTAL_SERVICE must be init or portal" >&2
    exit 1
    ;;
esac
