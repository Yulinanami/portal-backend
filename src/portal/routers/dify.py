"""智能体广场（Dify）与收藏 HTTP 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.dify import (
    AgentFavoritesResponse,
    AgentListQuery,
    AgentListResponse,
    AgentSnapshotResponse,
    AgentSubsectionResponse,
    AgentTemplatesResponse,
)
from portal.services.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.services.integrations.dify import (
    fetch_agent_section,
    fetch_agent_snapshot,
    fetch_agent_templates,
    fetch_agents_list,
    fetch_personal_favorites,
    update_personal_favorite,
)

router = APIRouter(tags=["agent"])


@router.get("/api/v1/favorites", response_model=ApiResponse[AgentFavoritesResponse])
async def get_favorites(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[AgentFavoritesResponse]:
    res = await fetch_personal_favorites(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, res)


@router.put(
    "/api/v1/favorites/{object_link_id}",
    response_model=ApiResponse[AgentFavoritesResponse],
)
@router.delete(
    "/api/v1/favorites/{object_link_id}",
    response_model=ApiResponse[AgentFavoritesResponse],
)
async def set_favorite(
    object_link_id: int,
    request: Request,
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[AgentFavoritesResponse]:
    res = await update_personal_favorite(
        session=db,
        user=auth.user,
        object_link_id=object_link_id,
        starred=request.method == "PUT",
        settings=settings,
        redis_helper=redis_helper,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, res)


@router.get("/api/v1/agents", response_model=ApiResponse[AgentListResponse])
async def list_agents(
    request: Request,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[AgentListQuery, Query()],
) -> ApiResponse[AgentListResponse]:
    model_out, meta = await fetch_agents_list(
        session=db,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/agent-templates", response_model=ApiResponse[AgentTemplatesResponse])
async def list_agent_templates(
    request: Request,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[AgentTemplatesResponse]:
    model_out, meta = await fetch_agent_templates(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/agents/snapshot", response_model=ApiResponse[AgentSnapshotResponse])
async def get_agents_snapshot(
    request: Request,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[AgentSnapshotResponse]:
    model_out, meta = await fetch_agent_snapshot(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/agent-sessions", response_model=ApiResponse[AgentSubsectionResponse])
@router.get("/api/v1/agent-knowledge-bases", response_model=ApiResponse[AgentSubsectionResponse])
async def get_agent_subsection(
    request: Request,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[AgentSubsectionResponse]:
    section = "conversations" if request.url.path.endswith("/agent-sessions") else "datasets"
    res = await fetch_agent_section(
        session=db,
        section=section,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(
        response,
        res,
        meta={
            "data_origin": "api",
            "storage": "upstream",
            "scope": res.scope,
            "state": res.state,
            "sources": ["dify"],
            "missing_fields": [section] if res.state != "ready" else [],
        },
    )
