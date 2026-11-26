"""Redis 连接管理、分布式单飞锁、隔离缓存与上游熔断封装。"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import orjson
import redis.asyncio as aioredis
from redis.exceptions import RedisError, ResponseError

from portal.core.config import Settings, get_settings

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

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
        """基于 SET NX EX + Lua token 释放的轻量分布式锁。"""
        token = secrets.token_urlsafe(16)
        deadline = time.monotonic() + wait_timeout
        acquired = False
        while True:
            if await self.client.set(key, token, ex=ttl_seconds, nx=True):
                acquired = True
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await self.client.eval(_RELEASE_LOCK_LUA, 1, key, token)
                except ResponseError:
                    # Pure-Python FakeRedis without lupa lacks Lua eval; safe fallback for tests.
                    if await self.client.get(key) == token:
                        await self.client.delete(key)
                except RedisError:
                    pass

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
            if count == 1:
                await self.client.expire(fail_key, window_seconds)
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
