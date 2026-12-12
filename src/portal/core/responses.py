"""统一 JSON 响应封套、ETag 乐观锁头与全局异常处理。"""

from __future__ import annotations

from typing import Any

import orjson
import structlog
from asgi_correlation_id import correlation_id
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from redis.exceptions import RedisError
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import IntegrityError, OperationalError

_logger = structlog.get_logger("portal.exceptions")


def current_request_id() -> str:
    return correlation_id.get() or ""


def _json_response(
    content: dict[str, Any],
    *,
    status_code: int,
    headers: dict[str, str],
) -> Response:
    return Response(
        content=orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS),
        status_code=status_code,
        media_type="application/json",
        headers=headers,
    )


def ok_response(
    data: Any = None,
    *,
    message: str = "",
    meta: dict[str, Any] | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    etag_version: int | str | None = None,
    cache_control: str = "no-store",
) -> Response:
    """构造对齐原门户契约的统一成功 JSON 响应。"""
    final_meta: dict[str, Any] = {
        "state": "ready",
        "data_origin": "portal",
        "scope": "self",
    }
    if meta:
        final_meta.update(meta)

    if etag_version is None and isinstance(data, dict) and "row_version" in data:
        etag_version = data["row_version"]

    resp_headers: dict[str, str] = {"Cache-Control": cache_control}
    if etag_version is not None:
        resp_headers["ETag"] = f'"{etag_version}"'
    if headers:
        resp_headers.update(headers)

    body = {
        "code": "OK",
        "message": message,
        "request_id": current_request_id(),
        "data": data,
        "meta": final_meta,
    }
    return _json_response(body, status_code=status_code, headers=resp_headers)


def error_response(
    *,
    code: str,
    message: str,
    status_code: int,
    data: Any = None,
    headers: dict[str, str] | None = None,
) -> Response:
    resp_headers = {"Cache-Control": "no-store"}
    if headers:
        resp_headers.update(headers)
    return _json_response(
        {
            "code": code,
            "message": message,
            "request_id": current_request_id(),
            "data": data,
            "meta": {"state": "error", "data_origin": "portal", "scope": "self"},
        },
        status_code=status_code,
        headers=resp_headers,
    )


SHORT_CACHE = "public, max-age=60"
LONG_CACHE = "public, max-age=31536000, immutable"
PUBLIC_META = {"scope": "public", "source": "portal"}


def _format_validation_error(error: dict[str, Any]) -> str:
    """把 Pydantic 错误定位到具体字段，便于前端与排查直接看出是哪个参数。"""
    location = [
        str(part)
        for part in error.get("loc", ())
        if part not in ("body", "query", "path", "header", "cookie")
    ]
    field = ".".join(location)
    message = str(error.get("msg") or "参数校验失败")
    return f"{field}: {message}" if field else message


def register_exception_handlers(app: FastAPI) -> None:
    """为 FastAPI 实例注册全局统一异常处理器。"""

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> Response:
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code") or "REQUEST_FAILED")
            message = str(detail.get("message") or "请求失败。")
            data = detail.get("data")
        else:
            code = "UNAUTHENTICATED" if exc.status_code == 401 else "REQUEST_FAILED"
            message = str(detail or "请求失败。")
            data = {"login_url": "/login"} if exc.status_code == 401 else None
        if exc.status_code >= 500:
            _logger.error(
                "http_exception",
                status_code=exc.status_code,
                code=code,
                detail=message,
            )
        elif exc.status_code in (403, 429):
            _logger.warning(
                "http_exception",
                status_code=exc.status_code,
                code=code,
                detail=message,
            )
        else:
            _logger.debug(
                "http_exception",
                status_code=exc.status_code,
                code=code,
                detail=message,
            )
        return error_response(
            code=code,
            message=message,
            status_code=exc.status_code,
            data=data,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> Response:
        errors = exc.errors()
        detail = _format_validation_error(errors[0]) if errors else "参数校验失败"
        _logger.warning("validation_error", status_code=422, detail=detail)
        return error_response(
            code="INVALID_PARAMETERS",
            message=f"请求参数不合法：{detail}",
            status_code=422,
        )

    @app.exception_handler(IntegrityError)
    async def handle_integrity_error(_request: Request, exc: IntegrityError) -> Response:
        _logger.warning(
            "db_integrity_error",
            status_code=409,
            error=str(exc.orig or exc),
        )
        return error_response(
            code="DATA_CONFLICT",
            message="数据唯一约束或关联状态冲突，请刷新后重试。",
            status_code=409,
        )

    @app.exception_handler(OperationalError)
    async def handle_db_operational_error(
        _request: Request, exc: OperationalError
    ) -> Response:
        _logger.error("db_operational_error", status_code=503, exc_info=exc)
        return error_response(
            code="DATABASE_UNAVAILABLE",
            message="数据库服务暂时不可用，请稍后重试。",
            status_code=503,
        )

    @app.exception_handler(RedisError)
    async def handle_redis_error(_request: Request, exc: RedisError) -> Response:
        _logger.error("redis_error", status_code=503, exc_info=exc)
        return error_response(
            code="DATABASE_UNAVAILABLE",
            message="缓存与会话服务暂时不可用，请稍后重试。",
            status_code=503,
        )

    @app.exception_handler(RateLimitExceeded)
    async def handle_rate_limit(_request: Request, exc: RateLimitExceeded) -> Response:
        _logger.warning("rate_limit_exceeded", status_code=429, detail=str(exc))
        return error_response(
            code="RATE_LIMITED",
            message="操作过于频繁，请稍后再试。",
            status_code=429,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> Response:
        _logger.error("unhandled_exception", status_code=500, exc_info=exc)
        return error_response(
            code="INTERNAL_ERROR",
            message="服务器内部错误，请稍后重试。",
            status_code=500,
        )
