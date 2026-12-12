"""新闻栏目、文章状态机与 Docker Volume 图片魔数校验服务。"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

import filetype
from fastapi import HTTPException
from markdown_it import MarkdownIt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.crypto import sha256_bytes_hex
from portal.core.security import assert_version
from portal.database import CST, format_cst_date, utcnow_naive
from portal.models import NewsArticle, NewsAsset, NewsCategory, User
from portal.schemas.common import DeleteResponse
from portal.schemas.news import (
    AdminNewsCategoryListResponse,
    AdminNewsCategoryResponse,
    AdminNewsDetailResponse,
    AdminNewsItemResponse,
    AdminNewsListQuery,
    AdminNewsListResponse,
    NewsArticleCreate,
    NewsAssetUploadResponse,
    NewsCategoryCreate,
    NewsCategoryListResponse,
    NewsCategoryMutationResponse,
    NewsCategoryResponse,
    NewsCategoryUpdate,
    NewsListResponse,
    NewsPublicDetailResponse,
    NewsPublicItemResponse,
    NewsPublicListQuery,
    NewsStatus,
    NewsStatusResponse,
)
from portal.services.auth.service import write_audit_log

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
SUMMARY_CHARS = 120
MIN_PUBLISHED = datetime(2020, 1, 1)

_MARKDOWN = MarkdownIt("commonmark").enable("table")


def beijing_now() -> datetime:
    return utcnow_naive() + timedelta(hours=8)


def parse_cst_time(value: Any) -> datetime | None:
    """将北京时间输入字符串转为 UTC 无时区 datetime。"""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).strip())
        except ValueError as exc:
            raise HTTPException(400, "发布时间格式或范围不正确。") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CST)
    return moment.astimezone(UTC).replace(tzinfo=None)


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


_ASSET_PATH_PREFIX = "/api/v1/news/assets/"


class _HtmlMediaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() not in ("img", "a"):
            return
        for key, val in attrs:
            if key.lower() in ("src", "href") and val:
                self.urls.append(val)


def extract_referenced_asset_ids(markdown: Any) -> set[int]:
    """用 markdown-it-py 语法流与 HTMLParser 抽取正文引用的 `/api/v1/news/assets/{id}`。"""
    source = str(markdown or "")
    if _ASSET_PATH_PREFIX not in source:
        return set()

    raw_urls: list[str] = []
    html_parser = _HtmlMediaParser()
    for token in _MARKDOWN.parse(source):
        if token.type == "html_block" and token.content:
            html_parser.feed(token.content)
        elif token.type == "inline":
            for child in token.children or []:
                if child.type == "image":
                    src = child.attrGet("src")
                    if isinstance(src, str):
                        raw_urls.append(src)
                elif child.type == "link_open":
                    href = child.attrGet("href")
                    if isinstance(href, str):
                        raw_urls.append(href)
                elif child.type == "html_inline" and child.content:
                    html_parser.feed(child.content)
    raw_urls.extend(html_parser.urls)

    asset_ids: set[int] = set()
    for raw_url in raw_urls:
        path = urlsplit(raw_url.strip()).path
        if path.startswith(_ASSET_PATH_PREFIX):
            tail = path[len(_ASSET_PATH_PREFIX) :]
            if tail.isdecimal():
                asset_ids.add(int(tail))
    return asset_ids


def detect_image_mime(content: bytes) -> str | None:
    """依据二进制真实格式识别图片 MIME，不轻信客户端申报。"""
    kind = filetype.guess(content)
    if kind is None or kind.mime not in MIME_EXTENSIONS:
        return None
    return str(kind.mime)


def _cover_url(asset_id: int | None) -> str:
    return f"/api/v1/news/assets/{asset_id}" if asset_id else ""


def _serialize_public_item(article: NewsArticle, cat: NewsCategory) -> NewsPublicItemResponse:
    return NewsPublicItemResponse(
        id=int(article.id),
        title=article.title,
        summary=article.summary or "",
        category_code=cat.code,
        category_name=cat.name,
        pinned=int(article.pinned or 0),
        published_at=format_cst_date(article.published_at, with_time=True, empty=""),
        cover=_cover_url(article.cover_asset_id),
        author=article.author_name or "",
    )


def _serialize_admin_item(article: NewsArticle, cat: NewsCategory) -> AdminNewsItemResponse:
    status = cast(NewsStatus, article.status)
    return AdminNewsItemResponse(
        id=int(article.id),
        title=article.title,
        summary=article.summary or "",
        category_code=cat.code,
        category_name=cat.name,
        pinned=int(article.pinned or 0),
        published_at=format_cst_date(article.published_at, with_time=True, empty=""),
        cover=_cover_url(article.cover_asset_id),
        author=article.author_name or "",
        status=status,
        status_name=STATUS_NAMES.get(article.status, ""),
        updated_at=format_cst_date(article.updated_at, with_time=True, empty=""),
        row_version=int(article.row_version),
        cover_asset_id=int(article.cover_asset_id) if article.cover_asset_id else None,
    )


def _serialize_admin_detail(article: NewsArticle, cat: NewsCategory) -> AdminNewsDetailResponse:
    status = cast(NewsStatus, article.status)
    return AdminNewsDetailResponse(
        id=int(article.id),
        title=article.title,
        summary=article.summary or "",
        category_code=cat.code,
        category_name=cat.name,
        pinned=int(article.pinned or 0),
        published_at=format_cst_date(article.published_at, with_time=True, empty=""),
        cover=_cover_url(article.cover_asset_id),
        author=article.author_name or "",
        status=status,
        status_name=STATUS_NAMES.get(article.status, ""),
        updated_at=format_cst_date(article.updated_at, with_time=True, empty=""),
        row_version=int(article.row_version),
        cover_asset_id=int(article.cover_asset_id) if article.cover_asset_id else None,
        body_markdown=article.body_markdown,
    )


async def _query_categories_and_counts(
    session: AsyncSession,
    *,
    only_visible: bool,
) -> tuple[list[NewsCategory], dict[int, int]]:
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
    return cats, {int(cid): int(n) for cid, n in counts_rows}


async def list_public_categories(session: AsyncSession) -> NewsCategoryListResponse:
    """查询公开可见栏目列表及已发布文章计数。"""
    cats, counts = await _query_categories_and_counts(session, only_visible=True)
    return NewsCategoryListResponse(
        items=[
            NewsCategoryResponse(
                id=int(cat.id),
                code=cat.code,
                name=cat.name,
                sort_order=int(cat.sort_order),
                is_visible=int(cat.is_visible),
                count=counts.get(int(cat.id), 0),
            )
            for cat in cats
        ]
    )


async def list_admin_categories(session: AsyncSession) -> AdminNewsCategoryListResponse:
    """查询管理端全量栏目列表（含隐藏栏目与版本号）。"""
    cats, counts = await _query_categories_and_counts(session, only_visible=False)
    return AdminNewsCategoryListResponse(
        items=[
            AdminNewsCategoryResponse(
                id=int(cat.id),
                code=cat.code,
                name=cat.name,
                sort_order=int(cat.sort_order),
                is_visible=int(cat.is_visible),
                count=counts.get(int(cat.id), 0),
                row_version=int(cat.row_version),
            )
            for cat in cats
        ]
    )


def _public_article_clauses(now: datetime) -> tuple[Any, ...]:
    """真正对公众可见的新闻过滤条件（已发布 + 发布时间已到 + 栏目可见）。"""
    return (
        NewsArticle.status == STATUS_PUBLISHED,
        NewsArticle.published_at.is_not(None),
        NewsArticle.published_at <= now,
        NewsCategory.is_visible == 1,
    )


async def list_public_articles(
    session: AsyncSession,
    query: NewsPublicListQuery,
) -> NewsListResponse:
    """分页查询公开可见的新闻列表。"""
    p = max(1, min(int(query.page), 500))
    s = max(1, min(int(query.page_size), 50))
    now = utcnow_naive()
    base_cond: list[Any] = list(_public_article_clauses(now))
    if query.category:
        base_cond.append(NewsCategory.code == query.category)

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
    if query.category:
        found_cat = await session.scalar(
            select(NewsCategory).where(NewsCategory.code == query.category)
        )
        if found_cat and found_cat.is_visible:
            cat_name = found_cat.name

    return NewsListResponse(
        category=query.category,
        category_name=cat_name,
        page=p,
        page_size=s,
        total=total,
        items=[_serialize_public_item(art, cat) for art, cat in rows],
    )


async def is_archived_article(session: AsyncSession, news_id: int) -> bool:
    """判断文章是否曾经发布过（当前因栏目隐藏、文章下线或定时未到不在公开集合）。"""
    found = await session.scalar(
        select(NewsArticle.id).where(
            NewsArticle.id == news_id,
            NewsArticle.published_at.is_not(None),
        )
    )
    return found is not None


async def get_public_article(
    session: AsyncSession, news_id: int
) -> NewsPublicDetailResponse | None:
    """读取单篇公开可见的新闻详情。"""
    now = utcnow_naive()
    row = (
        await session.execute(
            select(NewsArticle, NewsCategory)
            .join(NewsCategory, NewsCategory.id == NewsArticle.category_id)
            .where(NewsArticle.id == news_id, *_public_article_clauses(now))
        )
    ).first()
    if row is None:
        return None
    art, cat = row
    return NewsPublicDetailResponse(
        id=int(art.id),
        title=art.title,
        summary=art.summary or "",
        category_code=cat.code,
        category_name=cat.name,
        pinned=int(art.pinned or 0),
        published_at=format_cst_date(art.published_at, with_time=True, empty=""),
        cover=_cover_url(art.cover_asset_id),
        author=art.author_name or "",
        body_markdown=art.body_markdown,
        updated_at=format_cst_date(art.updated_at, with_time=True, empty=""),
    )


async def list_admin_articles(
    session: AsyncSession,
    query: AdminNewsListQuery,
) -> AdminNewsListResponse:
    """管理端分页筛选文章列表。"""
    p = max(1, min(int(query.page), 500))
    s = max(1, min(int(query.page_size), 100))
    if query.status not in ("all", *STATUSES):
        raise HTTPException(400, "状态不正确。")

    conds: list[Any] = []
    if query.status != "all":
        conds.append(NewsArticle.status == query.status)
    if query.category:
        conds.append(NewsCategory.code == query.category)
    if query.q:
        conds.append(
            NewsArticle.title.icontains(query.q, autoescape=True)
            | NewsArticle.summary.icontains(query.q, autoescape=True)
        )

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
    return AdminNewsListResponse(
        page=p,
        page_size=s,
        total=total,
        items=[_serialize_admin_item(art, cat) for art, cat in rows],
    )


async def get_admin_article(
    session: AsyncSession, news_id: int
) -> AdminNewsDetailResponse | None:
    """读取管理端新闻文章完整详情。"""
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
    return _serialize_admin_detail(art, cat)


def _clean_article_payload(payload: NewsArticleCreate) -> dict[str, Any]:
    published_utc = parse_cst_time(payload.published_at)
    if published_utc is not None:
        if not (MIN_PUBLISHED <= published_utc <= beijing_now() + timedelta(days=3650)):
            raise HTTPException(400, "发布时间格式或范围不正确。")

    return {
        "title": payload.title,
        "body_markdown": payload.body_markdown,
        "summary": payload.summary or summary_for(payload.body_markdown),
        "status": payload.status,
        "pinned": 1 if payload.pinned else 0,
        "published_at": published_utc,
        "category_code": payload.category_code,
        "cover_asset_id": payload.cover_asset_id or None,
    }


async def save_article(
    session: AsyncSession,
    *,
    actor: User,
    payload: NewsArticleCreate,
    request_id: str,
    client_ip: str,
    news_id: int | None = None,
    expected_version: int | None = None,
) -> AdminNewsDetailResponse:
    """新增或编辑新闻文章，校验栏目、封面与状态机流转。"""
    cleaned = _clean_article_payload(payload)
    cat = await session.scalar(
        select(NewsCategory).where(NewsCategory.code == cleaned["category_code"])
    )
    if cat is None:
        raise HTTPException(400, "栏目不存在。")
    if cleaned["cover_asset_id"] is not None:
        asset = await session.get(NewsAsset, cleaned["cover_asset_id"])
        if asset is None:
            raise HTTPException(400, "封面图片不存在。")

    now = utcnow_naive()
    old: NewsArticle | None = None
    if news_id is not None:
        stmt = select(NewsArticle).where(NewsArticle.id == news_id).with_for_update()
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
    new_status: Literal["draft", "published", "offline"],
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> NewsStatusResponse:
    """按状态机变更文章状态。"""
    stmt = select(NewsArticle).where(NewsArticle.id == news_id).with_for_update()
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
    return NewsStatusResponse(
        id=int(art.id),
        status=cast(NewsStatus, art.status),
        published_at=format_cst_date(art.published_at, with_time=True, empty=""),
        row_version=int(art.row_version),
    )


async def delete_article(
    session: AsyncSession,
    *,
    actor: User,
    news_id: int,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> DeleteResponse:
    """删除新闻文章并记录审计日志。"""
    stmt = select(NewsArticle).where(NewsArticle.id == news_id).with_for_update()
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
    return DeleteResponse(id=int(news_id), deleted=True)


async def save_category(
    session: AsyncSession,
    *,
    actor: User,
    payload: NewsCategoryCreate | NewsCategoryUpdate,
    request_id: str,
    client_ip: str,
    category_id: int | None = None,
    expected_version: int | None = None,
) -> NewsCategoryMutationResponse:
    """新增或更新新闻栏目，保证至少一个显示中的栏目。"""
    current: NewsCategory | None = None
    if category_id is not None:
        stmt = select(NewsCategory).where(NewsCategory.id == category_id).with_for_update()
        current = await session.scalar(stmt)
        if current is None:
            raise HTTPException(404, "栏目不存在。")
        assert_version(current.row_version, expected_version)

    code = payload.code or ""
    if current is None:
        if not code:
            raise HTTPException(422, "栏目标识不能为空。")
    else:
        if code and code != current.code:
            raise HTTPException(400, "栏目标识不可修改。")
        code = current.code

    name = payload.name if payload.name is not None else (current.name if current else "")
    if not name:
        raise HTTPException(422, "栏目名称不能为空。")

    if "sort_order" in payload.model_fields_set and payload.sort_order is not None:
        sort_order = payload.sort_order
    elif "sort_order" in payload.model_fields_set:
        sort_order = 0
    else:
        sort_order = current.sort_order if current else 0

    if "is_visible" in payload.model_fields_set:
        is_visible = 1 if payload.is_visible else 0
    else:
        is_visible = current.is_visible if current else 1

    if current is not None and current.is_visible == 1 and is_visible == 0:
        vis_stmt = select(NewsCategory).where(NewsCategory.is_visible == 1).with_for_update()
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
    return NewsCategoryMutationResponse(
        id=int(saved.id),
        code=saved.code,
        name=saved.name,
        sort_order=int(saved.sort_order),
        is_visible=int(saved.is_visible),
        row_version=int(saved.row_version),
    )


async def delete_category(
    session: AsyncSession,
    *,
    actor: User,
    category_id: int,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> DeleteResponse:
    """删除空新闻栏目，防止删光可见栏目或删除仍含文章的栏目。"""
    stmt = select(NewsCategory).where(NewsCategory.id == category_id).with_for_update()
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
        vis_stmt = select(NewsCategory).where(NewsCategory.is_visible == 1).with_for_update()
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
    return DeleteResponse(id=int(category_id), deleted=True)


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
) -> NewsAssetUploadResponse:
    """校验二进制图片魔数并原子落盘去重。"""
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
        return NewsAssetUploadResponse(
            id=int(found.id),
            url=_cover_url(found.id),
            mime=found.mime,
            bytes=len(content),
            deduped=True,
        )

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
    return NewsAssetUploadResponse(
        id=int(asset.id),
        url=_cover_url(asset.id),
        mime=detected,
        bytes=len(content),
        deduped=False,
    )


def _resolve_existing_asset(assets_dir: Path, rel_path: str) -> Path | None:
    base = assets_dir.resolve()
    target = (base / rel_path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


async def _is_asset_referenced(
    session: AsyncSession,
    asset_id: int,
    *,
    only_published: bool,
) -> bool:
    cover_stmt = select(NewsArticle.id).where(NewsArticle.cover_asset_id == asset_id)
    body_stmt = select(NewsArticle.body_markdown).where(
        NewsArticle.body_markdown.contains(f"{_ASSET_PATH_PREFIX}{asset_id}")
    )
    if only_published:
        clauses = _public_article_clauses(utcnow_naive())
        cover_stmt = cover_stmt.join(
            NewsCategory, NewsCategory.id == NewsArticle.category_id
        ).where(*clauses)
        body_stmt = body_stmt.join(
            NewsCategory, NewsCategory.id == NewsArticle.category_id
        ).where(*clauses)
    if (await session.scalar(cover_stmt.limit(1))) is not None:
        return True

    bodies = (await session.scalars(body_stmt)).all()
    return any(asset_id in extract_referenced_asset_ids(body) for body in bodies)


async def load_asset_file(
    session: AsyncSession,
    asset_id: int,
    assets_dir: Path,
    *,
    allow_unpublished: bool = False,
) -> tuple[Path, str, str, bool] | None:
    """加载已授权访问的图片资产文件。"""
    asset = await session.get(NewsAsset, asset_id)
    if asset is None:
        return None
    is_published = await _is_asset_referenced(session, asset_id, only_published=True)
    if not is_published and not allow_unpublished:
        return None
    target = await asyncio.to_thread(_resolve_existing_asset, assets_dir, asset.storage_rel_path)
    if target is None:
        return None
    return target, asset.mime, asset.sha256, is_published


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
) -> DeleteResponse:
    """删除未被文章封面或正文引用的图片素材，并同步清理 Volume 文件。"""
    asset = await session.get(NewsAsset, asset_id)
    if asset is None:
        raise HTTPException(404, "图片不存在。")
    if await _is_asset_referenced(session, asset_id, only_published=False):
        raise HTTPException(409, "该图片正被文章作为封面或正文配图使用，请先更换或移除引用。")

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
    return DeleteResponse(id=int(asset_id), deleted=True)
