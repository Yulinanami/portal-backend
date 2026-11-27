"""Step 6 验收测试：老库只读抽数迁新（含 dry-run、加密、Volume 落盘与幂等重跑）。"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from portal.core.crypto import TokenCipher
from portal.db.base import Base
from portal.db.models import (
    AboutPage,
    AuditLog,
    Manual,
    ManualVersion,
    NewsArticle,
    NewsAsset,
    Notification,
    Platform,
    SystemSetting,
    User,
    UserAuthIdentity,
    UserFavorite,
    UserPlatformCredential,
)

# 兼容测试环境直接从根目录导入 scripts/migrate_from_v1.py
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from migrate_from_v1 import migrate_v1_to_v2  # noqa: E402

_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\xdac`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_v1_source_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE departments (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, status TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE research_groups (
            id INTEGER PRIMARY KEY, department_id INTEGER, code TEXT, name TEXT,
            status TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE portal_endpoints (
            code TEXT PRIMARY KEY, base_url TEXT, updated_at TEXT
        );
        CREATE TABLE portal_users (
            id INTEGER PRIMARY KEY, employee_no TEXT, issuer TEXT, subject TEXT,
            name TEXT, email TEXT, department_id INTEGER, primary_group_id INTEGER,
            role_code TEXT, status TEXT, authz_revision INTEGER, row_version INTEGER,
            created_at TEXT, updated_at TEXT, last_login_at TEXT, auth_email TEXT,
            hashed_password TEXT, newapi_token TEXT, newapi_user_id INTEGER,
            is_verified INTEGER
        );
        CREATE TABLE platforms (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, state TEXT, enabled INTEGER,
            entry_url TEXT, sso_mode TEXT, row_version INTEGER, updated_by INTEGER,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE platform_features (
            id INTEGER PRIMARY KEY, platform_id INTEGER, feature_code TEXT, name TEXT,
            entry_url TEXT, enabled INTEGER, sort INTEGER, row_version INTEGER,
            updated_at TEXT
        );
        CREATE TABLE portal_settings (
            id INTEGER PRIMARY KEY, message_types TEXT, row_version INTEGER,
            manual_library_version INTEGER, updated_by INTEGER, updated_at TEXT
        );
        CREATE TABLE portal_news_categories (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, sort_order INTEGER,
            is_visible INTEGER, row_version INTEGER, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE portal_news_assets (
            id INTEGER PRIMARY KEY, digest TEXT, mime TEXT, bytes BLOB, created_at TEXT
        );
        CREATE TABLE portal_news (
            id INTEGER PRIMARY KEY, category_id INTEGER, title TEXT, summary TEXT,
            body_markdown TEXT, cover_asset_id INTEGER, status TEXT, pinned INTEGER,
            published_at TEXT, author_user_id INTEGER, author_name TEXT,
            row_version INTEGER, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE portal_about (
            id INTEGER PRIMARY KEY, intro_markdown TEXT, org_markdown TEXT,
            row_version INTEGER, updated_by INTEGER, updated_at TEXT
        );
        CREATE TABLE manuals (
            id TEXT PRIMARY KEY, module_code TEXT, title TEXT, kind TEXT,
            markdown TEXT, refs TEXT, row_version INTEGER, updated_by INTEGER,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE manual_versions (
            id INTEGER PRIMARY KEY, manual_id TEXT, version INTEGER, title TEXT,
            module_code TEXT, kind TEXT, markdown TEXT, refs TEXT,
            updated_by INTEGER, created_at TEXT
        );
        CREATE TABLE source_objects (
            id INTEGER PRIMARY KEY, source_system TEXT, source_namespace TEXT,
            object_type TEXT, source_object_id TEXT, created_at TEXT
        );
        CREATE TABLE favorites (user_id INTEGER, object_ref_id INTEGER, created_at TEXT);
        CREATE TABLE notifications (
            id INTEGER PRIMARY KEY, source_system TEXT, source_event_id TEXT,
            data_origin TEXT, source_namespace TEXT, seed_batch_id INTEGER,
            recipient_user_id INTEGER, kind TEXT, title TEXT, description TEXT,
            object_ref_id INTEGER, business_status TEXT, detail_url TEXT,
            occurred_at TEXT, source_updated_at TEXT, received_at TEXT,
            retracted INTEGER, access_revision TEXT
        );
        CREATE TABLE notification_reads (notification_id INTEGER, user_id INTEGER, read_at TEXT);
        CREATE TABLE audit_logs (
            id INTEGER PRIMARY KEY, actor_user_id INTEGER, actor_name TEXT,
            action TEXT, object_type TEXT, object_id TEXT, result TEXT,
            request_id TEXT, ip TEXT, detail TEXT, created_at TEXT
        );
        """
    )
    ts = "2026-11-26 10:00:00"
    cur.execute(
        "INSERT INTO departments VALUES (1, 'd-ai', '智算中心', 'active', ?, ?)",
        (ts, ts),
    )
    cur.execute(
        "INSERT INTO research_groups VALUES (1, 1, 'g-crop', '智慧育种组', 'active', ?, ?)",
        (ts, ts),
    )
    # 用户1：本地超管；用户2：OIDC 科研员（含明文 newapi_token）；用户3：演示脏数据
    cur.execute(
        """INSERT INTO portal_users VALUES
        (1, NULL, NULL, NULL, '本地超管', 'null', 1, 1, 'super_admin', 'active',
         2, 3, ?, ?, ?, 'admin@local', 'pbkdf2$100$salt$hash', NULL, NULL, 1),
        (2, 'E002', 'http://192.168.200.136:8801', 'sub-2', '科研员2', 'e2@zaas.cn',
         1, 1, 'researcher', 'active', 1, 1, ?, ?, ?, NULL, NULL,
         'plain-sk-secret', 88, 1),
        (3, 'DEMO-9', 'urn:portal:local-demo', 'demo-sub', '演示账号', 'd@d.cn',
         1, 1, 'researcher', 'active', 1, 1, ?, ?, ?, NULL, NULL, 'demo-tok', 99, 1)
        """,
        (ts, ts, ts, ts, ts, ts, ts, ts, ts),
    )
    cur.execute(
        "INSERT INTO portal_endpoints VALUES "
        "('model', 'https://llm.custom.local', ?), "
        "('bridge', 'http://192.168.200.136:8801', ?)",
        (ts, ts),
    )
    cur.execute(
        "INSERT INTO platforms VALUES "
        "(1, 'research', '科研助手', 'connected', 1, 'https://res.local', 'oidc', 2, 1, ?, ?)",
        (ts, ts),
    )
    cur.execute(
        "INSERT INTO platform_features VALUES "
        "(1, 1, 'chart', '图表解析', 'https://res.local/chart', 1, 10, 1, ?)",
        (ts,),
    )
    cur.execute(
        "INSERT INTO portal_settings VALUES (1, '[\"任务通知\",\"系统公告\"]', 4, 7, 1, ?)",
        (ts,),
    )
    sha = hashlib.sha256(_PNG_1X1).hexdigest()
    cur.execute(
        "INSERT INTO portal_news_assets VALUES (5, ?, 'image/png', ?, ?)",
        (sha, _PNG_1X1, ts),
    )
    cur.execute(
        "INSERT INTO portal_news_categories VALUES (1, 'news', '新闻', 10, 1, 1, ?, ?)",
        (ts, ts),
    )
    cur.execute(
        "INSERT INTO portal_news VALUES "
        "(10, 1, '老新闻', '摘要', '正文![图](/api/v1/news/assets/5)', 5, "
        "'published', 1, ?, 3, '演示作者', 2, ?, ?)",
        (ts, ts, ts),
    )
    cur.execute("INSERT INTO portal_about VALUES (1, '新简介', '新架构', 3, 1, ?)", (ts,))
    cur.execute(
        "INSERT INTO manuals VALUES "
        "('m-1', 'global', '文档一', 'guide', '# Hi', 'R1', 2, 1, ?, ?)",
        (ts, ts),
    )
    cur.execute(
        "INSERT INTO manual_versions VALUES "
        "(1, 'm-1', 1, '文档一', 'global', 'guide', '# Old', 'R1', 1, ?)",
        (ts,),
    )
    cur.execute(
        "INSERT INTO source_objects VALUES "
        "(11, 'dify', 'portal-live', 'agent', 'dify-app-1', ?), "
        "(12, 'dify', 'portal-demo', 'agent', 'demo-app', ?)",
        (ts, ts),
    )
    cur.execute("INSERT INTO favorites VALUES (2, 11, ?), (3, 11, ?), (2, 12, ?)", (ts, ts, ts))
    cur.execute(
        """INSERT INTO notifications VALUES
        (100, 'newapi', 'ev-live', 'live', 'live', NULL, 2, '任务通知',
         '额度提醒', '说明', NULL, NULL, NULL, ?, ?, ?, 0, NULL),
        (101, 'research', 'ev-seed', 'seed', 'seed', 1, 2, '任务通知',
         '演示种子', '跳过', NULL, NULL, NULL, ?, ?, ?, 0, NULL)
        """,
        (ts, ts, ts, ts, ts, ts),
    )
    cur.execute("INSERT INTO notification_reads VALUES (100, 2, ?)", (ts,))
    cur.execute(
        "INSERT INTO audit_logs VALUES "
        "(50, 3, '演示账号', 'demo.op', 'user', '3', 'success', 'req-1', "
        "'127.0.0.1', '{\"x\":1}', ?)",
        (ts,),
    )
    conn.commit()
    conn.close()


async def test_migrate_from_v1_dry_run_encryption_volume_and_idempotency(tmp_path: Path) -> None:
    src_path = tmp_path / "v1_source.db"
    dst_path = tmp_path / "v2_target.db"
    assets_dir = tmp_path / "news-assets-vol"
    secret = "migration-test-secret-key-at-least-32-chars"

    _create_v1_source_db(src_path)
    src_url = f"sqlite+aiosqlite:///{src_path}"
    dst_url = f"sqlite+aiosqlite:///{dst_path}"

    target_engine = create_async_engine(dst_url)
    async with target_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await target_engine.dispose()

    # 1. dry-run 不写入数据库也不落盘新闻图片
    dry_stats = await migrate_v1_to_v2(
        source_url=src_url,
        target_url=dst_url,
        assets_dir=assets_dir,
        secret_key=secret,
        dry_run=True,
    )
    assert dry_stats.dry_run is True
    assert dry_stats.users_migrated == 2
    assert dry_stats.users_skipped_demo == 1
    assert not assets_dir.exists() or not any(assets_dir.rglob("*"))

    # 2. 正式执行两次验证幂等性
    stats_1 = await migrate_v1_to_v2(
        source_url=src_url,
        target_url=dst_url,
        assets_dir=assets_dir,
        secret_key=secret,
        dry_run=False,
    )
    stats_2 = await migrate_v1_to_v2(
        source_url=src_url,
        target_url=dst_url,
        assets_dir=assets_dir,
        secret_key=secret,
        dry_run=False,
    )
    assert stats_1.users_migrated == 2
    assert stats_2.users_migrated == 2

    check_engine = create_async_engine(dst_url)
    factory = async_sessionmaker(check_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as s:
            users = list((await s.scalars(select(User).order_by(User.id))).all())
            assert [u.id for u in users] == [1, 2]
            assert users[0].email is None  # 'null' 已清洗为 NULL

            idents = list((await s.scalars(select(UserAuthIdentity))).all())
            assert {(i.user_id, i.auth_type) for i in idents} == {
                (1, "local_password"),
                (2, "oidc"),
            }

            cred = await s.scalar(
                select(UserPlatformCredential).where(UserPlatformCredential.user_id == 2)
            )
            assert cred is not None
            assert TokenCipher(secret).decrypt_text(cred.encrypted_secret) == "plain-sk-secret"

            model_plat = await s.scalar(select(Platform).where(Platform.code == "model"))
            assert model_plat is not None and model_plat.base_url == "https://llm.custom.local"
            sys_row = await s.get(SystemSetting, 1)
            assert sys_row is not None and sys_row.manual_library_version == 7

            asset = await s.get(NewsAsset, 5)
            assert asset is not None
            disk_file = assets_dir / asset.storage_rel_path
            assert disk_file.is_file()
            assert hashlib.sha256(disk_file.read_bytes()).hexdigest() == asset.sha256

            article = await s.get(NewsArticle, 10)
            assert article is not None
            assert article.author_user_id is None  # 被跳过的演示作者置 NULL，避免悬空外键
            assert article.author_name == "演示作者"

            assert (await s.get(AboutPage, 1)) is not None
            assert (await s.get(Manual, "m-1")) is not None
            assert len(list((await s.scalars(select(ManualVersion))).all())) == 1

            favs = list((await s.scalars(select(UserFavorite))).all())
            assert len(favs) == 1 and favs[0].user_id == 2

            notifs = list((await s.scalars(select(Notification))).all())
            assert len(notifs) == 1
            assert notifs[0].read_at is not None  # 合并 notification_reads 成功

            audit = await s.get(AuditLog, 50)
            assert audit is not None and audit.actor_user_id is None
    finally:
        await check_engine.dispose()


async def test_migrate_from_v1_preserves_existing_pk_and_remaps_user_relations(
    tmp_path: Path,
) -> None:
    """目标库已存在初始化管理员(id=1)或工号对应不同主键时，绝不覆盖错人且外键全量重映射。"""
    src_path = tmp_path / "v1_src_collision.db"
    dst_path = tmp_path / "v2_dst_collision.db"
    assets_dir = tmp_path / "news-assets-collision"
    secret = "migration-test-secret-key-at-least-32-chars"

    _create_v1_source_db(src_path)
    src_url = f"sqlite+aiosqlite:///{src_path}"
    dst_url = f"sqlite+aiosqlite:///{dst_path}"

    target_engine = create_async_engine(dst_url)
    async with target_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(target_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as s:
            boot_admin = User(
                id=1,
                employee_no=None,
                name="预置初始管理员",
                role_code="super_admin",
                status="active",
            )
            pre_e2 = User(
                id=10,
                employee_no="E002",
                name="已有科研员",
                role_code="researcher",
                status="active",
            )
            s.add_all([boot_admin, pre_e2])
            await s.flush()
            s.add(
                UserAuthIdentity(
                    user_id=1,
                    auth_type="local_password",
                    issuer=None,
                    subject=None,
                    username="boot@local",
                    password_hash="pbkdf2$100$salt$boot",
                    is_verified=1,
                )
            )
            await s.commit()
    finally:
        await target_engine.dispose()

    stats = await migrate_v1_to_v2(
        source_url=src_url,
        target_url=dst_url,
        assets_dir=assets_dir,
        secret_key=secret,
        dry_run=False,
    )
    assert stats.users_migrated == 2

    check_engine = create_async_engine(dst_url)
    check_factory = async_sessionmaker(check_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with check_factory() as s:
            kept_boot = await s.get(User, 1)
            assert kept_boot is not None and kept_boot.name == "预置初始管理员"

            migrated_admin_uid = await s.scalar(
                select(UserAuthIdentity.user_id).where(
                    UserAuthIdentity.auth_type == "local_password",
                    UserAuthIdentity.username == "admin@local",
                )
            )
            assert migrated_admin_uid is not None and migrated_admin_uid not in (1, 10)

            about = await s.get(AboutPage, 1)
            manual = await s.get(Manual, "m-1")
            assert about is not None and about.updated_by == migrated_admin_uid
            assert manual is not None and manual.updated_by == migrated_admin_uid

            favs = list((await s.scalars(select(UserFavorite))).all())
            assert len(favs) == 1 and favs[0].user_id == 10

            notifs = list((await s.scalars(select(Notification))).all())
            assert len(notifs) == 1
            assert notifs[0].recipient_user_id == 10 and notifs[0].read_at is not None

            cred = await s.scalar(
                select(UserPlatformCredential).where(UserPlatformCredential.user_id == 10)
            )
            assert cred is not None
    finally:
        await check_engine.dispose()


async def test_migrate_from_v1_rejects_weak_and_conflicting_identities_and_fixes_edge_cases(
    tmp_path: Path,
) -> None:
    """验证无业务标识中止、多身份冲突中止、审计日志防误去重与正文素材单遍正则替换。"""
    secret = "migration-test-secret-key-at-least-32-chars"

    # 1. 三项业务标识全空（含仅有 auth_email 无密码哈希的残缺账号）直接报错，防止重跑复制
    weak_src = tmp_path / "weak_src.db"
    weak_dst = tmp_path / "weak_dst.db"
    _create_v1_source_db(weak_src)
    conn = sqlite3.connect(weak_src)
    ts = "2026-11-26 10:00:00"
    conn.execute(
        "INSERT INTO portal_users VALUES "
        "(9, NULL, NULL, NULL, '无标老用户', NULL, 1, 1, 'researcher', 'active', "
        "1, 1, ?, ?, ?, NULL, NULL, NULL, NULL, 1), "
        "(10, NULL, NULL, NULL, '空密码邮箱用户', NULL, 1, 1, 'researcher', 'active', "
        "1, 1, ?, ?, ?, 'nopass@local', NULL, NULL, NULL, 1)",
        (ts, ts, ts, ts, ts, ts),
    )
    conn.commit()
    conn.close()
    eng_w = create_async_engine(f"sqlite+aiosqlite:///{weak_dst}")
    async with eng_w.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    await eng_w.dispose()
    with pytest.raises(ValueError, match=r"\[9, 10\]"):
        await migrate_v1_to_v2(
            source_url=f"sqlite+aiosqlite:///{weak_src}",
            target_url=f"sqlite+aiosqlite:///{weak_dst}",
            assets_dir=tmp_path / "vol-w",
            secret_key=secret,
        )

    # 2. 工号命中目标 A 而 auth_email 绑定在目标 B 时，必须报错中止而非静默错挂
    conf_src = tmp_path / "conf_src.db"
    conf_dst = tmp_path / "conf_dst.db"
    _create_v1_source_db(conf_src)
    conn = sqlite3.connect(conf_src)
    conn.execute("UPDATE portal_users SET auth_email='admin@local' WHERE id=2")
    conn.commit()
    conn.close()
    eng_c = create_async_engine(f"sqlite+aiosqlite:///{conf_dst}")
    async with eng_c.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    fac_c = async_sessionmaker(eng_c, class_=AsyncSession, expire_on_commit=False)
    async with fac_c() as s:
        u1 = User(id=1, employee_no=None, name="A", role_code="super_admin", status="active")
        u2 = User(id=2, employee_no="E002", name="B", role_code="researcher", status="active")
        s.add_all([u1, u2])
        await s.flush()
        s.add(
            UserAuthIdentity(
                user_id=1,
                auth_type="local_password",
                issuer=None,
                subject=None,
                username="admin@local",
                password_hash="h",
                is_verified=1,
            )
        )
        await s.commit()
    await eng_c.dispose()
    with pytest.raises(ValueError, match="命中多个不同账号"):
        await migrate_v1_to_v2(
            source_url=f"sqlite+aiosqlite:///{conf_src}",
            target_url=f"sqlite+aiosqlite:///{conf_dst}",
            assets_dir=tmp_path / "vol-c",
            secret_key=secret,
        )

    # 3. 审计日志同请求同秒不同 object_id 不得去重丢弃；素材 1->2 与 10 不得前缀误替换
    edge_src = tmp_path / "edge_src.db"
    edge_dst = tmp_path / "edge_dst.db"
    _create_v1_source_db(edge_src)
    conn = sqlite3.connect(edge_src)
    png_b = _PNG_1X1 + b"\x01"
    png_c = _PNG_1X1 + b"\x02"
    conn.execute(
        "INSERT INTO portal_news_assets VALUES (1, ?, 'image/png', ?, ?), "
        "(10, ?, 'image/png', ?, ?)",
        (
            hashlib.sha256(png_b).hexdigest(),
            png_b,
            ts,
            hashlib.sha256(png_c).hexdigest(),
            png_c,
            ts,
        ),
    )
    conn.execute(
        "UPDATE portal_news SET body_markdown="
        "'![a](/api/v1/news/assets/1) ![b](/api/v1/news/assets/10)' WHERE id=10"
    )
    conn.execute(
        "INSERT INTO audit_logs VALUES "
        "(51, 2, '科研员2', 'batch.op', 'doc', 'doc-1', 'success', 'req-same', "
        "'127.0.0.1', '{}', ?), "
        "(52, 2, '科研员2', 'batch.op', 'doc', 'doc-2', 'success', 'req-same', "
        "'127.0.0.1', '{}', ?)",
        (ts, ts),
    )
    conn.commit()
    conn.close()
    eng_e = create_async_engine(f"sqlite+aiosqlite:///{edge_dst}")
    async with eng_e.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    fac_e = async_sessionmaker(eng_e, class_=AsyncSession, expire_on_commit=False)
    async with fac_e() as s:
        # 预占 assets id=1（不同 sha256），迫使源素材 1 重映射为新自增 ID (2)
        s.add(
            NewsAsset(
                id=1,
                sha256="0" * 64,
                mime="image/png",
                size_bytes=1,
                storage_rel_path="00/x.png",
            )
        )
        await s.commit()
    await eng_e.dispose()

    await migrate_v1_to_v2(
        source_url=f"sqlite+aiosqlite:///{edge_src}",
        target_url=f"sqlite+aiosqlite:///{edge_dst}",
        assets_dir=tmp_path / "vol-e",
        secret_key=secret,
    )
    check_e = create_async_engine(f"sqlite+aiosqlite:///{edge_dst}")
    check_fe = async_sessionmaker(check_e, class_=AsyncSession, expire_on_commit=False)
    try:
        async with check_fe() as s:
            art = await s.get(NewsArticle, 10)
            assert art is not None
            assert "/api/v1/news/assets/2" in art.body_markdown
            assert "/api/v1/news/assets/10" in art.body_markdown
            audits = list((await s.scalars(select(AuditLog))).all())
            assert {a.object_id for a in audits} >= {"doc-1", "doc-2"}
    finally:
        await check_e.dispose()
