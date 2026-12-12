"""Redis 连接管理、分布式单飞锁、隔离缓存与上游熔断封装。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import orjson
import redis.asyncio as aioredis
from redis.exceptions import LockError, RedisError

from portal.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_redis_client: aioredis.Redis | None = None


def init_redis(
    settings: Settings | None = None,
    *,
    client: aioredis.Redis | None = None,
) -> aioredis.Redis:
    """初始化全局异步 Redis 客户端；测试时可直接注入 FakeRedis 实例。"""
    global _redis_client
    if client is not None:
        _redis_client = client
        return client
    cfg = settings or get_settings()
    _redis_client = aioredis.from_url(
        cfg.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=3.0,
        socket_timeout=3.0,
    )
    return _redis_client


def get_redis() -> aioredis.Redis:
    if _redis_client is None:
        return init_redis()
    return _redis_client


async def close_redis() -> None:
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
    _redis_client = None


class RedisHelper:
    """面向门户业务的轻量 Redis 辅助器。"""

    def __init__(self, client: aioredis.Redis) -> None:
        self.client = client

    async def get_json(self, key: str) -> Any | None:
        raw = await self.client.get(key)
        if raw is None:
            return None
        return orjson.loads(raw)

    async def set_json(self, key: str, value: Any, ttl_seconds: int) -> None:
        encoded = orjson.dumps(value).decode("utf-8")
        await self.client.set(key, encoded, ex=ttl_seconds)

    async def getdel_json(self, key: str) -> Any | None:
        """原子读取并删除键（用于 OIDC/MSSO login_state 一次性消费）。"""
        raw = await self.client.getdel(key)
        if raw is None:
            return None
        return orjson.loads(raw)

    async def delete(self, *keys: str) -> int:
        clean = [k for k in keys if k]
        if not clean:
            return 0
        return int(await self.client.delete(*clean))

    async def delete_prefix(self, prefix: str) -> int:
        keys: list[str] = []
        async for key in self.client.scan_iter(match=f"{prefix}*", count=200):
            keys.append(str(key))
        if not keys:
            return 0
        return int(await self.client.delete(*keys))

    @asynccontextmanager
    async def distributed_lock(
        self,
        key: str,
        ttl_seconds: int = 20,
        wait_timeout: float = 5.0,
    ) -> AsyncIterator[bool]:
        """基于 redis-py `Lock` 的分布式锁；未取到锁时以 `False` 降级。"""
        lock = self.client.lock(
            key,
            timeout=ttl_seconds,
            blocking_timeout=wait_timeout,
            thread_local=False,
            raise_on_release_error=False,
        )
        acquired = bool(await lock.acquire())
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await lock.release()
                except LockError:
                    logger.warning("释放分布式锁失败（可能已超时过期）: %s", key)

    async def is_breaker_open(self, system: str) -> bool:
        try:
            return bool(await self.client.exists(f"portal:breaker:{system}:open"))
        except RedisError:
            return False

    async def record_upstream_failure(
        self,
        system: str,
        *,
        threshold: int = 5,
        window_seconds: int = 30,
        open_seconds: int = 20,
    ) -> bool:
        """累计上游连续故障；达到阈值返回 True 并开启短时熔断。"""
        fail_key = f"portal:breaker:{system}:fails"
        open_key = f"portal:breaker:{system}:open"
        try:
            count = int(await self.client.incr(fail_key))
            await self.client.expire(fail_key, window_seconds, nx=True)
            if count >= threshold:
                await self.client.set(open_key, "1", ex=open_seconds)
                return True
        except RedisError:
            pass
        return False

    async def reset_breaker(self, system: str) -> None:
        try:
            await self.client.delete(
                f"portal:breaker:{system}:fails",
                f"portal:breaker:{system}:open",
            )
        except RedisError:
            pass
