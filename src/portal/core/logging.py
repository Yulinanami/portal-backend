"""结构化日志配置：structlog + asgi-correlation-id + 可选 ES 异步批量上报。"""

from __future__ import annotations

import atexit
import json
import logging
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog
from asgi_correlation_id import correlation_id

from portal.core.config import Settings

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "private_key",
)
_ES_QUEUE_MAX = 20000
_es_handler: ESHandler | None = None


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("***" if _is_sensitive_key(k) and v not in (None, "") else _redact_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_sensitive(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    for key, val in list(event_dict.items()):
        if _is_sensitive_key(key) and val not in (None, ""):
            event_dict[key] = "***"
        elif isinstance(val, (dict, list)):
            event_dict[key] = _redact_value(val)
    return event_dict


def _make_context_injector(app_env: str, service: str = "portal") -> Any:
    def _inject(
        _logger: Any,
        _method_name: str,
        event_dict: dict[str, Any],
    ) -> dict[str, Any]:
        event_dict.setdefault("service", service)
        event_dict.setdefault("env", app_env)
        event_dict.setdefault("request_id", correlation_id.get() or "-")
        return event_dict

    return _inject


def _build_bulk_body(docs: list[dict[str, Any]], prefix: str) -> bytes:
    index = f"{prefix}-{datetime.now(UTC).strftime('%Y.%m.%d')}"
    lines: list[str] = []
    for doc in docs:
        lines.append(json.dumps({"index": {"_index": index}}))
        lines.append(json.dumps(doc, ensure_ascii=False, default=str))
    return ("\n".join(lines) + "\n").encode("utf-8")


class ESHandler(logging.Handler):
    """非阻塞有界队列 + 后台线程批量 `_bulk` 上报 Elasticsearch；故障回落 stderr。"""

    def __init__(
        self,
        es_url: str,
        prefix: str,
        service: str,
        level: int = logging.INFO,
        flush_interval: float = 2.0,
        batch_size: int = 200,
        timeout: float = 3.0,
    ) -> None:
        super().__init__(level)
        self.es_url = es_url.rstrip("/")
        self.prefix = prefix
        self.service = service
        self.flush_interval = flush_interval
        self.batch_size = batch_size
        self.timeout = timeout
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=_ES_QUEUE_MAX)
        self._stop = threading.Event()
        self._warned = False
        self._pending: list[dict[str, Any]] = []
        self._worker = threading.Thread(target=self._run, name="es-log-writer", daemon=True)
        self._worker.start()
        atexit.register(self.close)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if "/healthz" in msg:
                return
            self.queue.put_nowait(self._to_doc(record, msg))
        except (queue.Full, Exception):
            pass

    def _to_doc(self, record: logging.LogRecord, msg: str) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "@timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "service": getattr(record, "service", self.service),
            "message": msg,
            "module": record.module,
            "func": record.funcName,
            "line": record.lineno,
            "thread": record.threadName,
        }
        req_id = getattr(record, "request_id", None) or correlation_id.get()
        if req_id:
            doc["request_id"] = req_id
        if record.exc_info:
            doc["exception"] = logging.Formatter().formatException(record.exc_info)
        return doc

    def _run(self) -> None:
        while not self._stop.is_set():
            batch = self._pending
            self._pending = []
            deadline = time.monotonic() + self.flush_interval
            while len(batch) < self.batch_size:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    break
                try:
                    batch.append(self.queue.get(timeout=min(remain, self.flush_interval)))
                except queue.Empty:
                    break
            if not batch:
                continue
            if not self._bulk(batch):
                if len(batch) <= 1000:
                    self._pending = batch
                else:
                    for doc in batch:
                        sys.stderr.write(json.dumps(doc, ensure_ascii=False, default=str) + "\n")

    def _bulk(self, docs: list[dict[str, Any]]) -> bool:
        body = _build_bulk_body(docs, self.prefix)
        req = urllib.request.Request(
            f"{self.es_url}/_bulk",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-ndjson"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
            self._warned = False
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            if not self._warned:
                sys.stderr.write(f"[es-log] ES 暂不可用，日志保留重试: {exc}\n")
                self._warned = True
            return False

    def close(self) -> None:
        self._stop.set()
        try:
            if self._worker.is_alive():
                self._worker.join(timeout=min(self.timeout + 1, 2.0))
        except RuntimeError:
            pass
        super().close()


async def write_es_documents(
    docs: list[dict[str, Any]],
    *,
    settings: Settings,
    prefix: str | None = None,
    request_timeout: float = 3.0,
) -> bool:
    """异步批量写入 Elasticsearch（供前端日志上报等 HTTP 端点复用）；未启用或失败返回 False。"""
    if not settings.es_enabled or not docs:
        return False
    es_url = (settings.es_url or "http://es:9200").strip().rstrip("/")
    target_prefix = (prefix or settings.es_frontend_index_prefix or "portal-frontend").strip()
    body = _build_bulk_body(docs, target_prefix)
    try:
        async with httpx.AsyncClient(timeout=request_timeout, follow_redirects=False) as client:
            resp = await client.post(
                f"{es_url}/_bulk",
                content=body,
                headers={"Content-Type": "application/x-ndjson"},
            )
            return resp.status_code < 400
    except (httpx.HTTPError, OSError, ValueError):
        return False


def shutdown_es_logging() -> None:
    """应用退出时安全停止 ES 后台日志线程。"""
    global _es_handler
    if _es_handler is not None:
        _es_handler.close()
        _es_handler = None


def configure_logging(
    log_level: str = "INFO",
    *,
    app_env: str = "prod",
    settings: Settings | None = None,
) -> None:
    """统一标准库 logging 与 structlog 输出为 ES 友好的结构化日志。"""
    global _es_handler
    shutdown_es_logging()
    service = (settings.portal_service.strip() if settings else "") or "portal"
    level = getattr(logging, log_level.upper(), logging.INFO)
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        _make_context_injector(app_env, service=service),
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="@timestamp"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _redact_sensitive,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    renderer: Any = (
        structlog.dev.ConsoleRenderer()
        if app_env == "dev"
        else structlog.processors.JSONRenderer(ensure_ascii=False)
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    if settings is not None and settings.es_enabled:
        try:
            _es_handler = ESHandler(
                es_url=settings.es_url or "http://es:9200",
                prefix=settings.es_index_prefix or "portal-app",
                service=service,
                level=level,
            )
            root.addHandler(_es_handler)
        except Exception as exc:
            sys.stderr.write(f"[es-log] 初始化失败，仅输出 stdout: {exc}\n")

    for noisy in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(noisy)
        logger.handlers.clear()
        logger.propagate = True

    quiet_level = max(level, logging.WARNING)
    for quiet in ("httpx", "httpcore", "sqlalchemy.engine"):
        logging.getLogger(quiet).setLevel(quiet_level)
