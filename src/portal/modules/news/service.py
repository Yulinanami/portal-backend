"""新闻栏目、文章状态机与 Docker Volume 图片魔数校验服务。"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import filetype
from fastapi import HTTPException
from markdown_it import MarkdownIt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import write_audit_log
from portal.core.crypto import sha256_bytes_hex
from portal.core.db import CST, utcnow_naive
from portal.core.security import assert_version
from portal.db.models import NewsArticle, NewsAsset, NewsCategory, User

STATUS_DRAFT = "draft"
STATUS_PUBLISHED = "published"
STATUS_OFFLINE = "offline"
STATUSES = (STATUS_DRAFT, STATUS_PUBLISHED, STATUS_OFFLINE)
STATUS_NAMES = {
    STATUS_DRAFT: "草稿",
    STATUS_PUBLISHED: "已发布",
    STATUS_OFFLINE: "已下线",
}
TRANSITIONS: dict[str, set[str]] = {
    STATUS_DRAFT: {STATUS_DRAFT, STATUS_PUBLISHED},
    STATUS_PUBLISHED: {STATUS_PUBLISHED, STATUS_OFFLINE, STATUS_DRAFT},
    STATUS_OFFLINE: {STATUS_OFFLINE, STATUS_PUBLISHED, STATUS_DRAFT},
}

MIME_EXTENSIONS: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
MAX_IMAGE_BYTES = 1_572_864
MAX_BODY_CHARS = 100_000
MAX_TITLE = 120
MAX_SUMMARY = 300
SUMMARY_CHARS = 120
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d",
)
MIN_PUBLISHED = datetime(2020, 1, 1)

_MARKDOWN = MarkdownIt("commonmark").enable("table")


def beijing_now() -> datetime:
    return utcnow_naive() + timedelta(hours=8)


def stamp_beijing(value: datetime | None) -> str:
    if value is None:
        return ""
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return aware.astimezone(CST).strftime("%Y-%m-%d %H:%M")


def parse_cst_time(value: Any) -> datetime | None:
    """将北京时间输入字符串转为 UTC 无时区 datetime。"""
    if value in (None, ""):
        return None
    moment: datetime | None = None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        for pattern in TIME_FORMATS:
            try:
                moment = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
    if moment is None:
        raise HTTPException(400, "发布时间格式或范围不正确。")
    if moment.tzinfo is not None:
        return moment.astimezone(UTC).replace(tzinfo=None)
    return moment - timedelta(hours=8)


def summary_for(markdown: Any) -> str:
    """按 Markdown AST 抽取纯文本摘要（跳过代码块与表格，截断于 120 字）。"""
    source = str(markdown or "")
    if not source.strip():
        return ""
    blocks: list[str] = []
    table_depth = 0
    for token in _MARKDOWN.parse(source):
        if token.type == "table_open":
            table_depth += 1
            continue
        if token.type == "table_close":
            table_depth = max(0, table_depth - 1)
            continue
        if token.type != "inline" or table_depth > 0:
            continue
        text = _inline_text(token)
        if text.strip():
            blocks.append(text)
    plain = re.sub(r"\s+", " ", " ".join(blocks)).strip()
    if len(plain) <= SUMMARY_CHARS:
        return plain
    return plain[:SUMMARY_CHARS] + "…"


def _inline_text(token: Any) -> str:
    """拼接行内 token 的可见文本（保留链接文字与图片 alt，换行折叠为空格）。"""
    chunks: list[str] = []
    for child in token.children or []:
        if child.type in ("text", "code_inline"):
            chunks.append(child.content)
        elif child.type == "image":
            chunks.append(_inline_text(child))
        elif child.type in ("softbreak", "hardbreak"):
            chunks.append(" ")
    return "".join(chunks)


def detect_image_mime(content: bytes) -> str | None:
    """依据二进制真实格式识别图片 MIME，不轻信客户端申报。"""
    kind = filetype.guess(content)
    if kind is None or kind.mime not in MIME_EXTENSIONS:
        return None
    return str(kind.mime)


def _cover_url(asset_id: int | None) -> str:
    return f"/api/v1/news/assets/{asset_id}" if asset_id else ""


def _serialize_item(article: NewsArticle, cat: NewsCategory) -> dict[str, Any]:
    return {
        "id": int(article.id),
        "title": article.title,
        "summary": article.summary or "",
        "category_code": cat.code,
        "category_name": cat.name,
        "pinned": int(article.pinned or 0),
        "published_at": stamp_beijing(article.published_at),
        "cover": _cover_url(article.cover_asset_id),
        "author": article.author_name or "",
    }


def _serialize_admin_item(article: NewsArticle, cat: NewsCategory) -> dict[str, Any]:
    data = _serialize_item(article, cat)
    data.update(
        {
            "status": article.status,
            "status_name": STATUS_NAMES.get(article.status, ""),
            "updated_at": stamp_beijing(article.updated_at),
            "row_version": int(article.row_version),
            "cover_asset_id": int(article.cover_asset_id) if article.cover_asset_id else None,
        }
    )
    return data


def _serialize_full(article: NewsArticle, cat: NewsCategory) -> dict[str, Any]:
    data = _serialize_admin_item(article, cat)
    data["body_markdown"] = article.body_markdown
    return data


async def list_categories(
    session: AsyncSession,
    *,
    only_visible: bool = True,
) -> list[dict[str, Any]]:
    now = utcnow_naive()
    cat_stmt = select(NewsCategory).order_by(
        NewsCategory.sort_order.asc(), NewsCategory.id.asc()
    )
    if only_visible:
        cat_stmt = cat_stmt.where(NewsCategory.is_visible == 1)
    cats = list((await session.scalars(cat_stmt)).all())

    if only_visible:
        counts_rows = (
            await session.execute(
                select(NewsArticle.category_id, func.count(NewsArticle.id))
                .where(
                    NewsArticle.status == STATUS_PUBLISHED,
                    NewsArticle.published_at.is_not(None),
                    NewsArticle.published_at <= now,
                )
                .group_by(NewsArticle.category_id)
            )
        ).all()
    else:
        counts_rows = (
            await session.execute(
                select(NewsArticle.category_id, func.count(NewsArticle.id)).group_by(
                    NewsArticle.category_id
                )
            )
        ).all()
    counts = {int(cid): int(n) for cid, n in counts_rows}

    result: list[dict[str, Any]] = []
    for cat in cats:
        entry: dict[str, Any] = {
            "id": int(cat.id),
            "code": cat.code,
            "name": cat.name,
            "sort_order": int(cat.sort_order),
            "is_visible": int(cat.is_visible),
            "count": counts.get(int(cat.id), 0),
        }
        if not only_visible:
            entry["row_version"] = int(cat.row_version)
        result.append(entry)
    return result


async def list_public_articles(
    session: AsyncSession,
    *,
    category: str = "",
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    p = max(1, min(int(page), 500))
    s = max(1, min(int(page_size), 50))
    now = utcnow_naive()
    base_cond = [
        NewsArticle.status == STATUS_PUBLISHED,
        NewsArticle.published_at.is_not(None),
        NewsArticle.published_at <= now,
        NewsCategory.is_visible == 1,
    ]
    if category:
        base_cond.append(NewsCategory.code == category)

    total = int(
        (
            await session.scalar(
                select(func.count(NewsArticle.id))
                .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
                .where(*base_cond)
            )
        )
        or 0
    )
    rows = (
        await session.execute(
            select(NewsArticle, NewsCategory)
            .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
            .where(*base_cond)
            .order_by(
                NewsArticle.pinned.desc(),
                NewsArticle.published_at.desc(),
                NewsArticle.id.desc(),
            )
            .offset((p - 1) * s)
            .limit(s)
        )
    ).all()

    cat_name = ""
    if category:
        found_cat = await session.scalar(
            select(NewsCategory).where(NewsCategory.code == category)
        )
        if found_cat and found_cat.is_visible:
            cat_name = found_cat.name

    return {
        "category": category,
        "category_name": cat_name,
        "page": p,
        "page_size": s,
        "total": total,
        "items": [_serialize_item(art, cat) for art, cat in rows],
    }


async def get_public_article(session: AsyncSession, news_id: int) -> dict[str, Any] | None:
    now = utcnow_naive()
    row = (
        await session.execute(
            select(NewsArticle, NewsCategory)
            .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
            .where(
                NewsArticle.id == news_id,
                NewsArticle.status == STATUS_PUBLISHED,
                NewsArticle.published_at.is_not(None),
                NewsArticle.published_at <= now,
                NewsCategory.is_visible == 1,
            )
        )
    ).first()
    if row is None:
        return None
    art, cat = row
    data = _serialize_item(art, cat)
    data["body_markdown"] = art.body_markdown
    data["updated_at"] = stamp_beijing(art.updated_at)
    return data


async def list_admin_articles(
    session: AsyncSession,
    *,
    status: str = "all",
    category: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    p = max(1, min(int(page), 500))
    s = max(1, min(int(page_size), 100))
    if status not in ("all", *STATUSES):
        raise HTTPException(400, "状态不正确。")

    conds: list[Any] = []
    if status != "all":
        conds.append(NewsArticle.status == status)
    if category:
        conds.append(NewsCategory.code == category)
    if q:
        like = f"%{q}%"
        conds.append(NewsArticle.title.ilike(like) | NewsArticle.summary.ilike(like))

    total = int(
        (
            await session.scalar(
                select(func.count(NewsArticle.id))
                .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
                .where(*conds)
            )
        )
        or 0
    )
    rows = (
        await session.execute(
            select(NewsArticle, NewsCategory)
            .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
            .where(*conds)
            .order_by(NewsArticle.updated_at.desc(), NewsArticle.id.desc())
            .offset((p - 1) * s)
            .limit(s)
        )
    ).all()
    return {
        "page": p,
        "page_size": s,
        "total": total,
        "items": [_serialize_admin_item(art, cat) for art, cat in rows],
    }


async def get_admin_article(session: AsyncSession, news_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            select(NewsArticle, NewsCategory)
            .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
            .where(NewsArticle.id == news_id)
        )
    ).first()
    if row is None:
        return None
    art, cat = row
    return _serialize_full(art, cat)


def _clean_article_payload(data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()
    if not (1 <= len(title) <= MAX_TITLE):
        raise HTTPException(400, "请填写 1–120 字的标题。")

    body_raw = data.get("body_markdown")
    body = "" if body_raw is None else str(body_raw)
    if not body.strip() or len(body) > MAX_BODY_CHARS:
        raise HTTPException(400, "正文不能为空，且不超过 100000 字符。")

    summary = str(data.get("summary") or "").strip()
    if len(summary) > MAX_SUMMARY:
        raise HTTPException(400, "摘要不能超过 300 字。")

    status = str(data.get("status") or STATUS_DRAFT).strip()
    if status not in STATUSES:
        raise HTTPException(400, "状态不正确。")

    pinned_raw = data.get("pinned")
    if isinstance(pinned_raw, str):
        if pinned_raw not in ("0", "1", "true", "false", ""):
            raise HTTPException(400, "置顶参数不正确。")
        pinned = 1 if pinned_raw in ("1", "true") else 0
    elif pinned_raw in (None, True, False, 0, 1):
        pinned = 1 if pinned_raw else 0
    else:
        raise HTTPException(400, "置顶参数不正确。")

    published_utc = parse_cst_time(data.get("published_at"))
    if published_utc is not None:
        if not (MIN_PUBLISHED <= published_utc <= beijing_now() + timedelta(days=3650)):
            raise HTTPException(400, "发布时间格式或范围不正确。")

    cover_raw = data.get("cover_asset_id")
    if isinstance(cover_raw, str) and cover_raw.isdigit():
        cover_raw = int(cover_raw)
    if cover_raw not in (None, "", 0) and not isinstance(cover_raw, int):
        raise HTTPException(400, "封面图片不存在。")
    cover_id = int(cover_raw) if cover_raw else None

    return {
        "title": title,
        "body_markdown": body,
        "summary": summary or summary_for(body),
        "status": status,
        "pinned": pinned,
        "published_at": published_utc,
        "category_code": str(data.get("category_code") or "").strip(),
        "cover_asset_id": cover_id,
    }


async def save_article(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    request_id: str,
    client_ip: str,
    news_id: int | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    cleaned = _clean_article_payload(data)
    cat = await session.scalar(
        select(NewsCategory).where(NewsCategory.code == cleaned["category_code"])
    )
    if cat is None:
        raise HTTPException(400, "栏目不存在。")
    if cleaned["cover_asset_id"] is not None:
        asset = await session.get(NewsAsset, cleaned["cover_asset_id"])
        if asset is None:
            raise HTTPException(400, "封面图片不存在。")

    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    now = utcnow_naive()
    old: NewsArticle | None = None
    if news_id is not None:
        stmt = select(NewsArticle).where(NewsArticle.id == news_id)
        if use_for_update:
            stmt = stmt.with_for_update()
        old = await session.scalar(stmt)
        if old is None:
            raise HTTPException(404, "这条新闻不存在。")
        assert_version(old.row_version, expected_version)
        if cleaned["status"] not in TRANSITIONS.get(old.status, set()):
            raise HTTPException(400, "当前状态不能变更为该状态。")

    published_at = cleaned["published_at"]
    if published_at is None and cleaned["status"] == STATUS_PUBLISHED:
        published_at = old.published_at if (old is not None and old.published_at) else now
    elif cleaned["status"] != STATUS_PUBLISHED and published_at is None and old is not None:
        published_at = old.published_at

    if old is not None:
        old.category_id = cat.id
        old.title = cleaned["title"]
        old.summary = cleaned["summary"]
        old.body_markdown = cleaned["body_markdown"]
        old.cover_asset_id = cleaned["cover_asset_id"]
        old.status = cleaned["status"]
        old.pinned = cleaned["pinned"]
        old.published_at = published_at
        old.row_version += 1
        old.updated_at = now
        saved_id = old.id
        revision = old.row_version
        action = "news.update"
    else:
        created = NewsArticle(
            category_id=cat.id,
            title=cleaned["title"],
            summary=cleaned["summary"],
            body_markdown=cleaned["body_markdown"],
            cover_asset_id=cleaned["cover_asset_id"],
            status=cleaned["status"],
            pinned=cleaned["pinned"],
            published_at=published_at,
            author_user_id=actor.id,
            author_name=actor.name,
            row_version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(created)
        await session.flush()
        saved_id = created.id
        revision = 1
        action = "news.create"

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action=action,
        object_type="news",
        object_id=saved_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={
            "title": cleaned["title"],
            "category_code": cat.code,
            "status": cleaned["status"],
            "version": revision,
        },
    )
    await session.commit()
    res = await get_admin_article(session, saved_id)
    assert res is not None
    return res


async def change_article_status(
    session: AsyncSession,
    *,
    actor: User,
    news_id: int,
    new_status: str,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    if new_status not in STATUSES:
        raise HTTPException(400, "状态不正确。")
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(NewsArticle).where(NewsArticle.id == news_id)
    if use_for_update:
        stmt = stmt.with_for_update()
    art = await session.scalar(stmt)
    if art is None:
        raise HTTPException(404, "这条新闻不存在。")
    assert_version(art.row_version, expected_version)
    if new_status not in TRANSITIONS.get(art.status, set()):
        raise HTTPException(400, "当前状态不能变更为该状态。")

    old_status = art.status
    now = utcnow_naive()
    if new_status == STATUS_PUBLISHED and art.published_at is None:
        art.published_at = now
    art.status = new_status
    art.row_version += 1
    art.updated_at = now

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="news.status",
        object_type="news",
        object_id=art.id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"from": old_status, "to": new_status},
    )
    await session.commit()
    return {
        "id": int(art.id),
        "status": art.status,
        "published_at": stamp_beijing(art.published_at),
        "row_version": int(art.row_version),
    }


async def delete_article(
    session: AsyncSession,
    *,
    actor: User,
    news_id: int,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(NewsArticle).where(NewsArticle.id == news_id)
    if use_for_update:
        stmt = stmt.with_for_update()
    art = await session.scalar(stmt)
    if art is None:
        raise HTTPException(404, "这条新闻不存在。")
    assert_version(art.row_version, expected_version)
    title = art.title
    await session.delete(art)
    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="news.delete",
        object_type="news",
        object_id=news_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"title": title},
    )
    await session.commit()
    return {"id": int(news_id), "deleted": True}


async def save_category(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    request_id: str,
    client_ip: str,
    category_id: int | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    current: NewsCategory | None = None
    if category_id is not None:
        stmt = select(NewsCategory).where(NewsCategory.id == category_id)
        if use_for_update:
            stmt = stmt.with_for_update()
        current = await session.scalar(stmt)
        if current is None:
            raise HTTPException(404, "栏目不存在。")
        assert_version(current.row_version, expected_version)

    code = str(data.get("code") or "").strip()
    if current is None:
        if not CODE_PATTERN.match(code):
            raise HTTPException(400, "栏目标识只能用小写字母、数字和连字符，2–24 位。")
    else:
        if code and code != current.code:
            raise HTTPException(400, "栏目标识不可修改。")
        code = current.code

    name_raw = data.get("name", current.name if current else "")
    name = str(name_raw or "").strip()
    if not (1 <= len(name) <= 20):
        raise HTTPException(400, "栏目名称需为 1–20 字。")

    sort_raw = data.get("sort_order", current.sort_order if current else 0)
    sort_raw = 0 if sort_raw in (None, "") else sort_raw
    if not (isinstance(sort_raw, int) or str(sort_raw).isdigit()):
        raise HTTPException(400, "排序需为 0–999。")
    sort_order = int(sort_raw)
    if not (0 <= sort_order <= 999):
        raise HTTPException(400, "排序需为 0–999。")

    vis_raw = data.get("is_visible", current.is_visible if current else 1)
    if isinstance(vis_raw, str):
        is_visible = 0 if vis_raw in ("0", "false", "") else 1
    else:
        is_visible = 1 if vis_raw else 0

    if current is not None and current.is_visible == 1 and is_visible == 0:
        # 与删除可见栏目共用行锁保护最后一个可见栏目（修复 F21）。
        vis_stmt = select(NewsCategory).where(NewsCategory.is_visible == 1)
        if use_for_update:
            vis_stmt = vis_stmt.with_for_update()
        visible_cats = list((await session.scalars(vis_stmt)).all())
        if len(visible_cats) <= 1:
            raise HTTPException(409, "至少保留一个显示中的栏目。")

    dup = await session.scalar(select(NewsCategory).where(NewsCategory.code == code))
    if dup is not None and (current is None or dup.id != current.id):
        raise HTTPException(400, "栏目标识已存在。")

    now = utcnow_naive()
    if current is not None:
        current.name = name
        current.sort_order = sort_order
        current.is_visible = is_visible
        current.row_version += 1
        current.updated_at = now
        saved = current
        action = "news.category.update"
        detail: dict[str, Any] = {
            "code": code,
            "changed": ["name", "sort_order", "is_visible"],
        }
    else:
        saved = NewsCategory(
            code=code,
            name=name,
            sort_order=sort_order,
            is_visible=is_visible,
            row_version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(saved)
        await session.flush()
        action = "news.category.create"
        detail = {"code": code, "name": name}

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action=action,
        object_type="news_category",
        object_id=saved.id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail=detail,
    )
    await session.commit()
    return {
        "id": int(saved.id),
        "code": saved.code,
        "name": saved.name,
        "sort_order": int(saved.sort_order),
        "is_visible": int(saved.is_visible),
        "row_version": int(saved.row_version),
    }


async def delete_category(
    session: AsyncSession,
    *,
    actor: User,
    category_id: int,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(NewsCategory).where(NewsCategory.id == category_id)
    if use_for_update:
        stmt = stmt.with_for_update()
    current = await session.scalar(stmt)
    if current is None:
        raise HTTPException(404, "栏目不存在。")
    assert_version(current.row_version, expected_version)

    used_count = int(
        (
            await session.scalar(
                select(func.count(NewsArticle.id)).where(NewsArticle.category_id == category_id)
            )
        )
        or 0
    )
    if used_count > 0:
        raise HTTPException(409, f"该栏目下还有 {used_count} 条内容，请先迁移或删除。")

    if current.is_visible == 1:
        vis_stmt = select(NewsCategory).where(NewsCategory.is_visible == 1)
        if use_for_update:
            vis_stmt = vis_stmt.with_for_update()
        visible_cats = list((await session.scalars(vis_stmt)).all())
        if len(visible_cats) <= 1:
            raise HTTPException(409, "至少保留一个显示中的栏目。")

    code, name = current.code, current.name
    await session.delete(current)
    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="news.category.delete",
        object_type="news_category",
        object_id=category_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"code": code, "name": name},
    )
    await session.commit()
    return {"id": int(category_id), "deleted": True}


def _atomic_write_asset(assets_dir: Path, rel_path: str, content: bytes) -> Path:
    dest = (assets_dir / rel_path).resolve()
    base = assets_dir.resolve()
    if not dest.is_relative_to(base):
        raise HTTPException(400, "非法图片路径。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        return dest
    fd, tmp_name = tempfile.mkstemp(prefix=".asset_", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_name, dest)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return dest


async def store_asset(
    session: AsyncSession,
    *,
    actor: User,
    claimed_mime: str | None,
    content: bytes,
    assets_dir: Path,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    mime_clean = str(claimed_mime or "").strip().lower()
    if mime_clean not in MIME_EXTENSIONS:
        raise HTTPException(400, "只支持 PNG、JPEG、WebP、GIF 图片。")
    if not (0 < len(content) <= MAX_IMAGE_BYTES):
        raise HTTPException(413, "图片不能超过 1.5MB。")

    detected = detect_image_mime(content)
    if detected is None or detected != mime_clean:
        raise HTTPException(400, "图片真实二进制格式不受支持或与声明类型不一致。")

    digest = sha256_bytes_hex(content)
    ext = MIME_EXTENSIONS[detected]
    rel_path = f"{digest[:2]}/{digest}.{ext}"

    found = await session.scalar(select(NewsAsset).where(NewsAsset.sha256 == digest))
    if found is not None:
        _atomic_write_asset(assets_dir, found.storage_rel_path, content)
        await write_audit_log(
            session,
            actor_user_id=actor.id,
            actor_name=actor.name,
            action="news.asset.upload",
            object_type="news_asset",
            object_id=found.id,
            result="success",
            request_id=request_id,
            ip=client_ip,
            detail={"mime": detected, "bytes": len(content), "deduped": True},
        )
        await session.commit()
        return {
            "id": int(found.id),
            "url": _cover_url(found.id),
            "mime": found.mime,
            "bytes": len(content),
            "deduped": True,
        }

    _atomic_write_asset(assets_dir, rel_path, content)
    asset = NewsAsset(
        sha256=digest,
        mime=detected,
        size_bytes=len(content),
        storage_rel_path=rel_path,
        created_at=utcnow_naive(),
    )
    session.add(asset)
    await session.flush()

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="news.asset.upload",
        object_type="news_asset",
        object_id=asset.id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"mime": detected, "bytes": len(content), "deduped": False},
    )
    await session.commit()
    return {
        "id": int(asset.id),
        "url": _cover_url(asset.id),
        "mime": detected,
        "bytes": len(content),
        "deduped": False,
    }


def _resolve_existing_asset(assets_dir: Path, rel_path: str) -> Path | None:
    base = assets_dir.resolve()
    target = (base / rel_path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


async def load_asset_file(
    session: AsyncSession,
    asset_id: int,
    assets_dir: Path,
) -> tuple[Path, str, str] | None:
    asset = await session.get(NewsAsset, asset_id)
    if asset is None:
        return None
    target = await asyncio.to_thread(_resolve_existing_asset, assets_dir, asset.storage_rel_path)
    if target is None:
        return None
    return target, asset.mime, asset.sha256


def _remove_asset_file(assets_dir: Path, rel_path: str) -> None:
    target = _resolve_existing_asset(assets_dir, rel_path)
    if target is not None:
        target.unlink(missing_ok=True)


async def delete_asset(
    session: AsyncSession,
    *,
    actor: User,
    asset_id: int,
    assets_dir: Path,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    """删除未被文章引用的图片素材，并同步清理 Volume 文件。"""
    asset = await session.get(NewsAsset, asset_id)
    if asset is None:
        raise HTTPException(404, "图片不存在。")
    used = int(
        (
            await session.scalar(
                select(func.count(NewsArticle.id)).where(
                    NewsArticle.cover_asset_id == asset_id
                )
            )
        )
        or 0
    )
    if used:
        raise HTTPException(409, f"该图片正被 {used} 条新闻作为封面使用，请先更换封面。")

    rel_path = asset.storage_rel_path
    mime = asset.mime
    await session.delete(asset)
    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="news.asset.delete",
        object_type="news_asset",
        object_id=asset_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"mime": mime, "path": rel_path},
    )
    await session.commit()
    await asyncio.to_thread(_remove_asset_file, assets_dir, rel_path)
    return {"id": int(asset_id), "deleted": True}
