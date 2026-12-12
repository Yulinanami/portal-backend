"""新闻与通知公开接口及管理员维护接口。"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from portal.core.responses import (
    PUBLIC_META,
    SHORT_CACHE,
    current_request_id,
    ok_envelope,
)
from portal.core.security import parse_if_match
from portal.schemas.common import ApiResponse, DeleteResponse, PublicContextResponse
from portal.schemas.news import (
    AdminNewsCategoryListResponse,
    AdminNewsDetailResponse,
    AdminNewsListQuery,
    AdminNewsListResponse,
    NewsArchivedRedirectResponse,
    NewsArticleCreate,
    NewsArticleUpdate,
    NewsAssetUpload,
    NewsAssetUploadResponse,
    NewsCategoryCreate,
    NewsCategoryListResponse,
    NewsCategoryMutationResponse,
    NewsCategoryUpdate,
    NewsListResponse,
    NewsPublicDetailResponse,
    NewsPublicListQuery,
    NewsStatusResponse,
    NewsStatusUpdate,
)
from portal.services.auth.session import (
    AppSettings,
    CurrentAdmin,
    CurrentWriteAdmin,
    DBSession,
    OptionalAuth,
    public_context,
)
from portal.services.news import (
    change_article_status,
    delete_article,
    delete_asset,
    delete_category,
    get_admin_article,
    get_public_article,
    is_archived_article,
    list_admin_articles,
    list_admin_categories,
    list_public_articles,
    list_public_categories,
    load_asset_file,
    save_article,
    save_category,
    store_asset,
)

router = APIRouter(tags=["news"])


def _parse_news_id(value: str) -> int:
    if not value.isdigit():
        raise HTTPException(404, "这条通知不存在或已下线。")
    return int(value)


@router.get("/api/v1/news/context", response_model=ApiResponse[PublicContextResponse])
async def news_context(
    response: Response,
    auth: OptionalAuth,
) -> ApiResponse[PublicContextResponse]:
    return ok_envelope(response, public_context(auth), meta=PUBLIC_META)


@router.get("/api/v1/news/categories", response_model=ApiResponse[NewsCategoryListResponse])
async def public_categories(
    response: Response,
    db: DBSession,
) -> ApiResponse[NewsCategoryListResponse]:
    data = await list_public_categories(db)
    return ok_envelope(response, data, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/news", response_model=ApiResponse[NewsListResponse])
async def public_news_list(
    response: Response,
    db: DBSession,
    query: Annotated[NewsPublicListQuery, Query()],
) -> ApiResponse[NewsListResponse]:
    data = await list_public_articles(
        db,
        NewsPublicListQuery(
            category=query.category.strip(),
            page=query.page,
            page_size=query.page_size,
        ),
    )
    return ok_envelope(response, data, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/news/assets/{asset_id}")
async def serve_news_asset(
    asset_id: int,
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    if_none_match: Annotated[str, Header(alias="If-None-Match")] = "",
) -> Response:
    is_admin = auth is not None and auth.user.role_code in ("admin", "super_admin")
    loaded = await load_asset_file(
        db,
        asset_id,
        settings.news_assets_dir,
        allow_unpublished=is_admin,
    )
    if loaded is None:
        raise HTTPException(404, "图片不存在。")
    path, mime, sha256_digest, is_public_asset = loaded
    cache_hdr = SHORT_CACHE if is_public_asset else "private, no-store"
    etag = f'"{sha256_digest}"'
    cleaned_if_none_match = if_none_match.strip()
    if cleaned_if_none_match == etag or cleaned_if_none_match.strip('"') == sha256_digest:
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": cache_hdr},
        )
    return FileResponse(
        path,
        media_type=mime,
        headers={"ETag": etag, "Cache-Control": cache_hdr},
    )


@router.get(
    "/api/v1/news/{value}",
    response_model=ApiResponse[NewsPublicDetailResponse | NewsArchivedRedirectResponse],
)
async def public_news_detail(
    value: str,
    response: Response,
    db: DBSession,
) -> ApiResponse[NewsPublicDetailResponse | NewsArchivedRedirectResponse]:
    target = _parse_news_id(value)
    article = await get_public_article(db, target)
    if article is None:
        if await is_archived_article(db, target):
            return ok_envelope(
                response,
                NewsArchivedRedirectResponse(redirect="/news", reason="archived"),
                meta=PUBLIC_META,
                cache_control=SHORT_CACHE,
            )
        raise HTTPException(404, "这条通知不存在或已下线。")
    return ok_envelope(response, article, meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/admin/news", response_model=ApiResponse[AdminNewsListResponse])
async def admin_news_list(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
    query: Annotated[AdminNewsListQuery, Query()],
) -> ApiResponse[AdminNewsListResponse]:
    data = await list_admin_articles(
        db,
        AdminNewsListQuery(
            status=query.status,
            category=query.category.strip(),
            q=query.q.strip(),
            page=query.page,
            page_size=query.page_size,
        ),
    )
    return ok_envelope(response, data)


@router.get(
    "/api/v1/admin/news/categories",
    response_model=ApiResponse[AdminNewsCategoryListResponse],
)
async def admin_categories(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
) -> ApiResponse[AdminNewsCategoryListResponse]:
    return ok_envelope(response, await list_admin_categories(db))


@router.post(
    "/api/v1/admin/news/categories",
    response_model=ApiResponse[NewsCategoryMutationResponse],
)
async def create_category(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsCategoryCreate,
) -> ApiResponse[NewsCategoryMutationResponse]:
    saved = await save_category(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, saved)


@router.put(
    "/api/v1/admin/news/categories/{category_id}",
    response_model=ApiResponse[NewsCategoryMutationResponse],
)
async def update_category(
    category_id: int,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsCategoryUpdate,
) -> ApiResponse[NewsCategoryMutationResponse]:
    expected = parse_if_match(request)
    saved = await save_category(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        category_id=category_id,
        expected_version=expected,
    )
    return ok_envelope(response, saved)


@router.delete(
    "/api/v1/admin/news/categories/{category_id}",
    response_model=ApiResponse[DeleteResponse],
)
async def remove_category(
    category_id: int,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
) -> ApiResponse[DeleteResponse]:
    expected = parse_if_match(request)
    deleted = await delete_category(
        db,
        actor=auth.user,
        category_id=category_id,
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, deleted)


@router.post("/api/v1/admin/news/assets", response_model=ApiResponse[NewsAssetUploadResponse])
async def upload_news_asset(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: NewsAssetUpload,
) -> ApiResponse[NewsAssetUploadResponse]:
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
    return ok_envelope(response, result)


@router.delete("/api/v1/admin/news/assets/{asset_id}", response_model=ApiResponse[DeleteResponse])
async def remove_news_asset(
    asset_id: int,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
) -> ApiResponse[DeleteResponse]:
    deleted = await delete_asset(
        db,
        actor=auth.user,
        asset_id=asset_id,
        assets_dir=settings.news_assets_dir,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, deleted)


@router.get("/api/v1/admin/news/{value}", response_model=ApiResponse[AdminNewsDetailResponse])
async def admin_news_detail(
    value: str,
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
) -> ApiResponse[AdminNewsDetailResponse]:
    target = _parse_news_id(value)
    article = await get_admin_article(db, target)
    if article is None:
        raise HTTPException(404, "这条通知不存在。")
    return ok_envelope(response, article)


@router.post("/api/v1/admin/news", response_model=ApiResponse[AdminNewsDetailResponse])
async def create_news(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsArticleCreate,
) -> ApiResponse[AdminNewsDetailResponse]:
    saved = await save_article(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, saved)


@router.put("/api/v1/admin/news/{value}", response_model=ApiResponse[AdminNewsDetailResponse])
async def update_news(
    value: str,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsArticleUpdate,
) -> ApiResponse[AdminNewsDetailResponse]:
    target = _parse_news_id(value)
    expected = parse_if_match(request)
    saved = await save_article(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        news_id=target,
        expected_version=expected,
    )
    return ok_envelope(response, saved)


@router.patch("/api/v1/admin/news/{value}/status", response_model=ApiResponse[NewsStatusResponse])
async def patch_news_status(
    value: str,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: NewsStatusUpdate,
) -> ApiResponse[NewsStatusResponse]:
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
    return ok_envelope(response, saved)


@router.delete("/api/v1/admin/news/{value}", response_model=ApiResponse[DeleteResponse])
async def remove_news(
    value: str,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
) -> ApiResponse[DeleteResponse]:
    target = _parse_news_id(value)
    expected = parse_if_match(request)
    deleted = await delete_article(
        db,
        actor=auth.user,
        news_id=target,
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, deleted)
