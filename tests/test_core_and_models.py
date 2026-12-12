"""Step 2 验收测试：配置校验、加解密/Argon2id、Redis、18张表与 Alembic/Bootstrap。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

from portal.cli import run_bootstrap
from portal.core.config import Settings
from portal.core.crypto import (
    TokenCipher,
    hash_password,
    issuer_sha256_bytes,
    verify_and_update_password,
)
from portal.core.redis import RedisHelper
from portal.db.base import Base
from portal.db.models import (
    AboutPage,
    NewsCategory,
    Platform,
    SystemSetting,
    User,
    UserAuthIdentity,
    UserPlatformCredential,
)


def test_prod_settings_rejects_default_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.delenv("PORTAL_SECRET_KEY", raising=False)
    with pytest.raises(ValueError, match="PORTAL_SECRET_KEY"):
        Settings(_env_file=None)


def test_token_cipher_and_argon2_password_hash() -> None:
    cipher = TokenCipher("strong-key-for-fernet-derivation-12345")
    encrypted = cipher.encrypt_text("newapi-secret-token")
    assert encrypted != "newapi-secret-token"
    assert cipher.decrypt_text(encrypted) == "newapi-secret-token"

    fresh = hash_password("NewStrongPass!")
    assert fresh.startswith("$argon2")

    bad_ok, bad_up = verify_and_update_password("wrong", fresh)
    assert bad_ok is False and bad_up is None

    ok, upgraded = verify_and_update_password("NewStrongPass!", fresh)
    assert ok is True and upgraded is None


async def test_redis_helper_atomic_state_lock_and_breaker(fake_redis: RedisHelper) -> None:
    await fake_redis.set_json("portal:login_state:abc", {"nonce": "n1"}, ttl_seconds=60)
    first = await fake_redis.getdel_json("portal:login_state:abc")
    second = await fake_redis.getdel_json("portal:login_state:abc")
    assert first == {"nonce": "n1"}
    assert second is None

    async with fake_redis.distributed_lock("portal:lock:test:1", ttl_seconds=10) as acquired:
        assert acquired is True
    assert await fake_redis.client.get("portal:lock:test:1") is None

    assert await fake_redis.is_breaker_open("aistation") is False
    for _ in range(4):
        assert await fake_redis.record_upstream_failure("aistation", threshold=5) is False
    assert await fake_redis.record_upstream_failure("aistation", threshold=5) is True
    assert await fake_redis.is_breaker_open("aistation") is True
    await fake_redis.reset_breaker("aistation")
    assert await fake_redis.is_breaker_open("aistation") is False


def test_orm_metadata_has_expected_20_tables_and_mysql_ddl() -> None:
    assert len(Base.metadata.tables) == 20
    dialect = mysql.dialect()
    user_ddl = str(CreateTable(User.__table__).compile(dialect=dialect))
    ident_ddl = str(CreateTable(UserAuthIdentity.__table__).compile(dialect=dialect))
    assert "utf8mb4_0900_bin" in user_ddl
    assert "BINARY(32)" in ident_ddl
    assert "uk_auth_ext" in ident_ddl
    assert "uk_auth_local" in ident_ddl


async def test_identity_isolation_and_constraints(db_session: AsyncSession) -> None:
    u1 = User(employee_no="E001", name="张三", role_code="researcher")
    db_session.add(u1)
    await db_session.flush()

    ident = UserAuthIdentity(
        user_id=u1.id,
        auth_type="oidc",
        issuer="http://bridge.local:8801",
        subject="sub-001",
    )
    db_session.add(ident)
    await db_session.flush()
    assert ident.issuer_hash == issuer_sha256_bytes("http://bridge.local:8801")

    cred = UserPlatformCredential(
        user_id=u1.id,
        platform_code="newapi",
        bound_employee_no="E001",
        bound_origin="https://llm.ai.izaas.cn",
        encrypted_secret="enc-val",
    )
    db_session.add(cred)
    await db_session.commit()

    # 同一 issuer+subject 不允许绑定第二个用户
    u2 = User(employee_no="E002", name="李四", role_code="researcher")
    db_session.add(u2)
    await db_session.flush()
    db_session.add(
        UserAuthIdentity(
            user_id=u2.id,
            auth_type="oidc",
            issuer="http://bridge.local:8801",
            subject="sub-001",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_bootstrap_idempotency(
    db_session: AsyncSession,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PORTAL_ADMIN_USERNAME", "local_admin")
    monkeypatch.setenv("PORTAL_ADMIN_PASSWORD", "AdminPass#2026")
    monkeypatch.setenv("PORTAL_BOOTSTRAP_ADMIN", "Z001")
    cfg = Settings()

    first = await run_bootstrap(db_session, cfg)
    assert first["platforms_created"] == 6
    assert first["settings_created"] is True
    assert first["news_categories_created"] == 4
    assert first["about_created"] is True
    assert first["sso_admin_bootstrapped"] is True
    assert first["local_admin_bootstrapped"] is True
    assert first["super_admin_promoted"] is False

    # 二次重复执行完全幂等
    second = await run_bootstrap(db_session, cfg)
    assert second["platforms_created"] == 0
    assert second["settings_created"] is False
    assert second["news_categories_created"] == 0
    assert second["about_created"] is False
    assert second["local_admin_bootstrapped"] is False
    assert second["super_admin_promoted"] is False

    assert await db_session.scalar(select(func.count(Platform.id))) == 6
    assert await db_session.scalar(select(func.count(NewsCategory.id))) == 4
    assert await db_session.get(SystemSetting, 1) is not None
    assert await db_session.get(AboutPage, 1) is not None


def test_alembic_initial_migration_applies_cleanly(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.sqlite"
    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_file.as_posix()}")

    command.upgrade(alembic_cfg, "head")

    with sqlite3.connect(db_file) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version'"
            )
        }
    assert tables == set(Base.metadata.tables.keys())


async def test_core_url_builder_origin_and_breaker_ttl(
    fake_redis: RedisHelper,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException, Request

    from portal.core.config import clear_settings_cache
    from portal.core.security import check_origin

    cfg = Settings(
        _env_file=None,
        app_env="test",
        mysql_user="u@1",
        mysql_password="p#:",
        mysql_host="::1",
        mysql_port=3306,
        mysql_database="portal_v2",
        allowed_origins="https://Portal.Test:443/, http://local.test:80",
        trusted_proxies="127.0.0.1,10.0.0.0/8",
    )
    assert cfg.async_database_url == "mysql+asyncmy://u%401:p%23%3A@[::1]:3306/portal_v2?charset=utf8mb4"

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://portal.test")
    clear_settings_cache()
    try:
        def _req(headers: list[tuple[bytes, bytes]]) -> Request:
            scope = {
                "type": "http",
                "method": "POST",
                "scheme": "https",
                "path": "/api/v1/test",
                "headers": headers,
                "query_string": b"",
            }
            return Request(scope)

        # 默认端口与大小写应经 normalize_origin 规范化通过
        check_origin(_req([(b"host", b"other.test"), (b"origin", b"https://Portal.Test:443")]))
        check_origin(
            _req([(b"host", b"other.test"), (b"referer", b"https://portal.test:443/v2.html?a=1")])
        )
        with pytest.raises(HTTPException) as bad_origin:
            check_origin(_req([(b"host", b"other.test"), (b"origin", b"https://evil.test")]))
        assert bad_origin.value.status_code == 403
        with pytest.raises(HTTPException) as bad_ref:
            check_origin(_req([(b"host", b"other.test"), (b"referer", b"javascript:alert(1)")]))
        assert bad_ref.value.status_code == 403
    finally:
        clear_settings_cache()

    # 即使故障计数键意外缺少 TTL，后续 record_upstream_failure 也应通过 nx=True 自动补齐
    await fake_redis.client.set("portal:breaker:demo:fails", "2")
    assert await fake_redis.client.ttl("portal:breaker:demo:fails") == -1
    opened = await fake_redis.record_upstream_failure("demo", threshold=5, window_seconds=30)
    assert opened is False
    ttl = await fake_redis.client.ttl("portal:breaker:demo:fails")
    assert 0 < ttl <= 30
