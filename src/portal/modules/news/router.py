"""新闻与通知公开接口及管理员维护接口。"""

from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from portal.auth.session import (
    AppSettings,
    CurrentAdmin,
    CurrentWriteAdmin,
    DBSession,
    OptionalAuth,
)
from portal.core.responses import current_request_id, ok_response
from portal.core.security import parse_if_match
from portal.modules.news.schemas import (
    NewsArticleIn,
    NewsAssetIn,
    NewsCategoryIn,
    NewsStatusIn,
)
from portal.modules.news.service import (
    change_article_status,
    delete_article,
    delete_asset,
    delete_category,
    get_admin_article,
    get_public_article,
    list_admin_articles,
    list_categories,
    list_public_articles,
    load_asset_file,
    save_article,
    save_category,
    store_asset,
)

router = APIRouter()

SHORT_CACHE = "public, max-age=60"
LONG_CACHE = "public, max-age=31536000, immutable"
PUBLIC_META = {"scope": "public", "source": "portal"}


def _parse_news_id(value: str) -> int:
    if not value.isdigit():
        raise HTTPException(404, "这条新闻不存在或已下线。")
    return int(value)


@router.get("/api/v1/news/context")
async def news_context(auth: OptionalAuth) -> Response:
    if auth is None:
        return ok_response(
            {"signed_in": False, "can_edit": False, "csrf_token": ""},
            meta=PUBLIC_META,
        )
    is_admin = auth.user.role_code in ("admin", "super_admin")
    return ok_response(
        {
            "signed_in": True,
            "can_edit": is_admin,
            "csrf_token": str(auth.session.get("csrf_token") or "") if is_admin else "",
        },
        meta=PUBLIC_META,
    )


@router.get("/api/v1/news/categories")
async def public_categories(db: DBSession) -> Response:
    items = await list_categories(db, only_visible=True)
    return ok_response({"items": items}, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/news")
async def public_news_list(
    db: DBSession,
    category: str = "",
    page: int = 1,
    page_size: int = 10,
) -> Response:
    data = await list_public_articles(
        db,
        category=category.strip(),
        page=page,
        page_size=page_size,
    )
    return ok_response(data, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/news/assets/{asset_id}")
async def serve_news_asset(
    asset_id: int,
    request: Request,
    db: DBSession,
    settings: AppSettings,
) -> Response:
    loaded = await load_asset_file(db, asset_id, settings.news_assets_dir)
    if loaded is None:
        raise HTTPException(404, "图片不存在。")
    path, mime, sha256_digest = loaded
    etag = f'"{sha256_digest}"'
    if_none_match = request.headers.get("if-none-match", "").strip()
    if if_none_match == etag or if_none_match.strip('"') == sha256_digest:
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": LONG_CACHE},
        )
    return FileResponse(
        path,
        media_type=mime,
        headers={"ETag": etag, "Cache-Control": LONG_CACHE},
    )


@router.get("/api/v1/news/{value}")
async def public_news_detail(value: str, db: DBSession) -> Response:
    target = _parse_news_id(value)
    article = await get_public_article(db, target)
    if article is None:
        raise HTTPException(404, "这条新闻不存在或已下线。")
    return ok_response(article, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/admin/news")
async def admin_news_list(
    _auth: CurrentAdmin,
    db: DBSession,
    status: str = "all",
    category: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Response:
    data = await list_admin_articles(
        db,
        status=status,
        category=category.strip(),
        q=q.strip(),
        page=page,
        page_size=page_size,
    )
    return ok_response(data)


@router.get("/api/v1/admin/news/categories")
async def admin_categories(_auth: CurrentAdmin, db: DBSession) -> Response:
    return ok_response({"items": await list_categories(db, only_visible=False)})


@router.post("/api/v1/admin/news/categories")
async def create_category(
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsCategoryIn,
) -> Response:
    saved = await save_category(
        db,
        actor=auth.user,
        data=payload.model_dump(exclude_unset=True),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.put("/api/v1/admin/news/categories/{category_id}")
async def update_category(
    category_id: int,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsCategoryIn,
) -> Response:
    expected = parse_if_match(request)
    saved = await save_category(
        db,
        actor=auth.user,
        data=payload.model_dump(exclude_unset=True),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        category_id=category_id,
        expected_version=expected,
    )
    return ok_response(saved)


@router.delete("/api/v1/admin/news/categories/{category_id}")
async def remove_category(
    category_id: int,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
) -> Response:
    expected = parse_if_match(request)
    return ok_response(
        await delete_category(
            db,
            actor=auth.user,
            category_id=category_id,
            expected_version=expected,
            request_id=current_request_id(),
            client_ip=auth.client_ip,
        )
    )


@router.post("/api/v1/admin/news/assets")
async def upload_news_asset(
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: NewsAssetIn,
) -> Response:
    raw = payload.data_base64.strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        content = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "图片内容格式不正确。") from exc
    result = await store_asset(
        db,
        actor=auth.user,
        claimed_mime=payload.mime,
        content=content,
        assets_dir=settings.news_assets_dir,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(result)


@router.delete("/api/v1/admin/news/assets/{asset_id}")
async def remove_news_asset(
    asset_id: int,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
) -> Response:
    return ok_response(
        await delete_asset(
            db,
            actor=auth.user,
            asset_id=asset_id,
            assets_dir=settings.news_assets_dir,
            request_id=current_request_id(),
            client_ip=auth.client_ip,
        )
    )


@router.get("/api/v1/admin/news/{value}")
async def admin_news_detail(value: str, _auth: CurrentAdmin, db: DBSession) -> Response:
    target = _parse_news_id(value)
    article = await get_admin_article(db, target)
    if article is None:
        raise HTTPException(404, "这条新闻不存在。")
    return ok_response(article)


@router.post("/api/v1/admin/news")
async def create_news(
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsArticleIn,
) -> Response:
    saved = await save_article(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.put("/api/v1/admin/news/{value}")
async def update_news(
    value: str,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsArticleIn,
) -> Response:
    target = _parse_news_id(value)
    expected = parse_if_match(request)
    saved = await save_article(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        news_id=target,
        expected_version=expected,
    )
    return ok_response(saved)


@router.patch("/api/v1/admin/news/{value}/status")
async def patch_news_status(
    value: str,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsStatusIn,
) -> Response:
    target = _parse_news_id(value)
    expected = parse_if_match(request)
    saved = await change_article_status(
        db,
        actor=auth.user,
        news_id=target,
        new_status=payload.status,
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.delete("/api/v1/admin/news/{value}")
async def remove_news(
    value: str,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
) -> Response:
    target = _parse_news_id(value)
    expected = parse_if_match(request)
    return ok_response(
        await delete_article(
            db,
            actor=auth.user,
            news_id=target,
            expected_version=expected,
            request_id=current_request_id(),
            client_ip=auth.client_ip,
        )
    )
