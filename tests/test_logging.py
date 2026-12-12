"""结构化日志配置、脱敏、访问日志降噪与全局异常日志测试。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import pytest
import structlog
from asgi_correlation_id import correlation_id
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from portal.core.config import Settings
from portal.core.db import get_db
from portal.core.logging import configure_logging
from portal.core.redis import RedisHelper
from portal.main import create_app


def _capture_json_records(
    capsys: pytest.CaptureFixture[str],
) -> list[dict[str, object]]:
    out = capsys.readouterr().out
    records: list[dict[str, object]] = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            records.append(json.loads(line))
    return records


def test_structured_json_format_and_redaction(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", app_env="prod")
    token = correlation_id.set("req-log-test-1")
    try:
        logger = structlog.get_logger("portal.test")
        logger.info(
            "用户操作测试",
            password="plain-secret-password",
            nested={"authorization": "Bearer abc123", "safe_count": 3},
            api_key="sk-123456",
            status_code=200,
        )
    finally:
        correlation_id.reset(token)

    records = _capture_json_records(capsys)
    assert len(records) == 1
    rec = records[0]
    assert rec["@timestamp"]
    assert rec["service"] == "portal"
    assert rec["env"] == "prod"
    assert rec["request_id"] == "req-log-test-1"
    assert rec["level"] == "info"
    assert rec["logger"] == "portal.test"
    assert rec["event"] == "用户操作测试"
    assert rec["password"] == "***"
    assert rec["api_key"] == "***"
    assert rec["nested"] == {"authorization": "***", "safe_count": 3}
    assert rec["status_code"] == 200
    assert logging.getLogger("httpx").level >= logging.WARNING


async def test_access_log_quiet_healthz_and_unhandled_500(
    test_settings: Settings,
    db_engine: AsyncEngine,
    fake_redis: RedisHelper,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = fake_redis
    configure_logging("INFO", app_env="prod")
    app = create_app(settings=test_settings, manage_lifespan=False)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db

    @app.get("/_test/boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("boom-secret-detail")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="https://portal.test") as client:
        ok = await client.get("/healthz")
        assert ok.status_code == 200

        not_found = await client.get("/_test/not-found")
        assert not_found.status_code == 404

        boom = await client.get("/_test/boom")
        assert boom.status_code == 500
        body = boom.json()
        assert body["code"] == "INTERNAL_ERROR"
        assert "boom-secret-detail" not in body["message"]

    records = _capture_json_records(capsys)
    http_logs = [r for r in records if r.get("event") == "http_request"]
    # /healthz 200 在 INFO 级别降噪，不刷屏
    assert not any(r.get("path") == "/healthz" for r in http_logs)

    nf_log = next(r for r in http_logs if r.get("path") == "/_test/not-found")
    assert nf_log["level"] == "warning"
    assert nf_log["status_code"] == 404
    assert isinstance(nf_log["duration_ms"], (int, float))
    assert nf_log["request_id"] not in ("", "-")

    exc_logs = [r for r in records if r.get("event") == "unhandled_exception"]
    assert len(exc_logs) == 1
    assert exc_logs[0]["level"] == "error"
    assert "RuntimeError: boom-secret-detail" in str(exc_logs[0].get("exception", ""))
