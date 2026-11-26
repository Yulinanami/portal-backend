"""智能体广场（Dify）与收藏 HTTP 路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.core.responses import current_request_id, ok_response
from portal.integrations.dify.service import (
    fetch_agent_section,
    fetch_agent_snapshot,
    fetch_agent_templates,
    fetch_agents_list,
    fetch_personal_favorites,
    update_personal_favorite,
)

router = APIRouter()


@router.get("/api/v1/favorites")
async def get_favorites(
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_personal_favorites(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(res)


@router.put("/api/v1/favorites/{object_link_id}")
@router.delete("/api/v1/favorites/{object_link_id}")
async def set_favorite(
    object_link_id: int,
    request: Request,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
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
    return ok_response(res)


@router.get("/api/v1/agents")
async def list_agents(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    section: str = "published",
    q: str = "",
) -> Response:
    res = await fetch_agents_list(
        session=db,
        section=section,
        query=q,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/agent-templates")
async def list_agent_templates(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_agent_templates(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/agents/snapshot")
async def get_agents_snapshot(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_agent_snapshot(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/agent-sessions")
@router.get("/api/v1/agent-knowledge-bases")
async def get_agent_subsection(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    section = "conversations" if request.url.path.endswith("/agent-sessions") else "datasets"
    res = await fetch_agent_section(
        session=db,
        section=section,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(
        res,
        meta={
            "data_origin": "api",
            "storage": "upstream",
            "scope": res.get("scope", "self"),
            "state": res.get("state", "ready"),
            "sources": ["dify"],
            "missing_fields": [section] if res.get("state") != "ready" else [],
        },
    )
