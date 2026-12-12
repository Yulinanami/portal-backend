"""基础设施、ORM 元数据、Alembic 迁移与 CLI 引导测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers

from portal.cli import run_bootstrap
from portal.core.config import Settings, clear_settings_cache
from portal.core.crypto import TokenCipher, hash_password, verify_and_update_password
from portal.core.pagination import parse_page_args, slice_page_items
from portal.core.security import parse_if_match
from portal.models import AboutPage, NewsCategory, Platform, SystemSetting, User


def test_crypto_and_pagination_helpers() -> None:
    hashed = hash_password("Secret#2026")
    ok, _ = verify_and_update_password("Secret#2026", hashed)
    assert ok is True
    bad, _ = verify_and_update_password("wrong", hashed)
    assert bad is False

    cipher = TokenCipher("test-secret-key-at-least-32-bytes-long-1234")
    token = cipher.encrypt_json({"k": "v"})
    assert cipher.decrypt_json(token) == {"k": "v"}

    assert parse_page_args(2, 10, max_size=50) == (2, 10)
    with pytest.raises(HTTPException):
        parse_page_args(0, 500, max_size=50)
    paged, page, size, total = slice_page_items([1, 2, 3, 4, 5], page=2, page_size=2)
    assert (paged, page, size, total) == ([3, 4], 2, 2, 5)


def test_parse_if_match_variants() -> None:
    class _Req:
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = Headers(headers)

    assert parse_if_match(_Req({})) is None
    assert parse_if_match(_Req({"If-Match": '"3"'})) == 3
    assert parse_if_match(_Req({"If-Match": 'W/"7"'})) == 7


async def test_bootstrap_idempotency(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    second = await run_bootstrap(db_session, test_settings)
    assert second["platforms_created"] == 0
    assert second["settings_created"] is False
    assert second["news_categories_created"] == 0
    assert second["about_created"] is False

    platforms = (await db_session.scalars(select(Platform))).all()
    categories = (await db_session.scalars(select(NewsCategory))).all()
    about = await db_session.get(AboutPage, 1)
    sys_cfg = await db_session.get(SystemSetting, 1)
    super_admin = await db_session.scalar(
        select(User).where(User.role_code == "super_admin")
    )
    assert len(platforms) == 6
    assert len(categories) >= 4
    assert about is not None
    assert sys_cfg is not None
    assert super_admin is not None


def test_alembic_upgrade_head_on_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.sqlite3"
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    clear_settings_cache()
    try:
        command.upgrade(cfg, "head")
    finally:
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url
        clear_settings_cache()

    from sqlalchemy import create_engine

    sync_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
        assert {
            "users",
            "user_auth_identities",
            "platforms",
            "news_articles",
            "manuals",
            "notifications",
            "audit_logs",
        } <= tables
        with sync_engine.connect() as conn:
            ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            assert ver == "0001_initial_schema"
    finally:
        sync_engine.dispose()
