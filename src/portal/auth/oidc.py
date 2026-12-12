"""异步 OIDC 客户端：基于 httpx 通信 + Redis 发现/JWKS 缓存 + joserfc RS256 验签。"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any, cast

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet, KeySetSerialization
from joserfc.util import urlsafe_b64encode
from redis.exceptions import RedisError

from portal.core.config import Settings, normalize_origin
from portal.core.crypto import sha256_hex
from portal.core.redis import RedisHelper

_METADATA_TTL = 3600


class OIDCError(RuntimeError):
    """OIDC 发现、换码或 ID Token 验签失败。"""


def new_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii")
    return verifier, challenge


class AsyncOIDCClient:
    """面向外部已部署 OIDC 桥的异步客户端。"""

    def __init__(
        self,
        settings: Settings,
        redis_helper: RedisHelper,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._redis = redis_helper
        self._injected_client = http_client

    def _issuer(self, override_issuer: str | None = None) -> str:
        raw = override_issuer if override_issuer is not None else self._settings.oidc_issuer
        return raw.strip().rstrip("/")

    async def _fetch_json(self, url: str) -> dict[str, Any]:
        try:
            if self._injected_client is not None:
                resp = await self._injected_client.get(url)
                resp.raise_for_status()
                data = resp.json()
            else:
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError(f"无法请求 OIDC 端点：{exc}") from exc
        if not isinstance(data, dict):
            raise OIDCError("OIDC 端点返回非 JSON 对象")
        return data

    async def reset_cache(self) -> None:
        try:
            await self._redis.delete_prefix("portal:oidc:")
        except RedisError:
            pass

    def _assert_allowed_bridge_url(self, url: str, *, label: str) -> None:
        origin = normalize_origin(url)
        if not origin or origin not in self._settings.allowed_origins_for("bridge"):
            raise OIDCError(f"{label}不在部署允许的凭据接收范围内")

    async def get_metadata(self, issuer_override: str | None = None) -> dict[str, Any]:
        issuer = self._issuer(issuer_override)
        if not issuer:
            raise OIDCError("未配置 OIDC_ISSUER")
        self._assert_allowed_bridge_url(issuer, label="OIDC 身份源地址")
        cache_key = f"portal:oidc:meta:{sha256_hex(issuer)}"
        try:
            cached = await self._redis.get_json(cache_key)
            if isinstance(cached, dict):
                return cached
        except RedisError:
            pass

        meta = await self._fetch_json(f"{issuer}/.well-known/openid-configuration")
        if str(meta.get("issuer", "")).rstrip("/") != issuer:
            raise OIDCError("发现文档 issuer 与配置不一致")
        for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not meta.get(field):
                raise OIDCError(f"发现文档缺少 {field}")
        self._assert_allowed_bridge_url(str(meta["token_endpoint"]), label="OIDC 令牌端点")
        self._assert_allowed_bridge_url(str(meta["jwks_uri"]), label="OIDC JWKS 端点")
        try:
            await self._redis.set_json(cache_key, meta, ttl_seconds=_METADATA_TTL)
        except RedisError:
            pass
        return meta

    async def get_jwks(self, issuer_override: str | None = None) -> KeySet:
        issuer = self._issuer(issuer_override)
        self._assert_allowed_bridge_url(issuer, label="OIDC 身份源地址")
        cache_key = f"portal:oidc:jwks:{sha256_hex(issuer)}"
        raw_jwks: dict[str, Any] | None = None
        try:
            cached = await self._redis.get_json(cache_key)
            if isinstance(cached, dict):
                raw_jwks = cached
        except RedisError:
            pass

        if raw_jwks is None:
            meta = await self.get_metadata(issuer_override=issuer)
            jwks_uri = str(meta["jwks_uri"])
            self._assert_allowed_bridge_url(jwks_uri, label="OIDC JWKS 端点")
            raw_jwks = await self._fetch_json(jwks_uri)
            try:
                await self._redis.set_json(cache_key, raw_jwks, ttl_seconds=_METADATA_TTL)
            except RedisError:
                pass
        try:
            return KeySet.import_key_set(cast(KeySetSerialization, raw_jwks))
        except (ValueError, JoseError) as exc:
            raise OIDCError(f"无法解析桥 JWKS：{exc}") from exc

    async def authorize_url(
        self,
        *,
        state: str,
        nonce: str,
        challenge: str,
        redirect_uri: str,
        issuer_override: str | None = None,
    ) -> str:
        meta = await self.get_metadata(issuer_override=issuer_override)
        params = {
            "response_type": "code",
            "client_id": self._settings.oidc_client_id,
            "redirect_uri": redirect_uri,
            "scope": self._settings.oidc_scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return str(httpx.URL(str(meta["authorization_endpoint"])).copy_merge_params(params))

    async def exchange_code(
        self,
        *,
        code: str,
        verifier: str,
        redirect_uri: str,
        issuer_override: str | None = None,
    ) -> dict[str, Any]:
        meta = await self.get_metadata(issuer_override=issuer_override)
        token_ep = str(meta["token_endpoint"])
        self._assert_allowed_bridge_url(token_ep, label="OIDC 令牌端点")
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self._settings.oidc_client_id,
            "client_secret": self._settings.oidc_client_secret,
            "code_verifier": verifier,
        }
        try:
            if self._injected_client is not None:
                resp = await self._injected_client.post(
                    str(meta["token_endpoint"]),
                    data=payload,
                    headers={"Accept": "application/json"},
                )
            else:
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                    resp = await client.post(
                        str(meta["token_endpoint"]),
                        data=payload,
                        headers={"Accept": "application/json"},
                    )
        except httpx.HTTPError as exc:
            raise OIDCError(f"连接桥 token 端点失败：{exc}") from exc

        if resp.status_code >= 400:
            raise OIDCError(f"桥 token 端点返回 {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise OIDCError("桥 token 端点返回非 JSON") from exc
        if not isinstance(body, dict) or not body.get("id_token"):
            raise OIDCError("桥未返回 id_token")
        return body

    async def verify_id_token(
        self,
        *,
        id_token: str,
        nonce: str,
        issuer_override: str | None = None,
    ) -> dict[str, Any]:
        issuer = self._issuer(issuer_override)
        client_id = self._settings.oidc_client_id
        jwks_set = await self.get_jwks(issuer_override=issuer)
        claims_registry = jwt.JWTClaimsRegistry(
            leeway=60,
            iss={"essential": True, "values": [issuer, f"{issuer}/"]},
            aud={"essential": True, "value": client_id},
            nonce={"essential": True, "value": nonce},
            sub={"essential": True},
            exp={"essential": True},
            iat={"essential": True},
        )
        try:
            token = jwt.decode(id_token, jwks_set, algorithms=["RS256"])
            claims_registry.validate(token.claims)
            claims = token.claims
        except (JoseError, ValueError, TypeError) as exc:
            raise OIDCError(f"id_token 校验失败：{exc}") from exc

        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        if (len(audiences) > 1 or claims.get("azp")) and claims.get("azp") != client_id:
            raise OIDCError("id_token azp 不匹配")
        if not str(claims.get("sub") or "").strip():
            raise OIDCError("id_token 缺少 sub")

        iss = str(claims["iss"]).rstrip("/")

        from portal.auth.service import parse_job_title_codes

        employee = str(
            claims.get("person_code")
            or claims.get("preferred_username")
            or claims["sub"]
        ).strip()
        title_codes = parse_job_title_codes(
            claims, fields_csv=self._settings.portal_job_title_fields
        )
        return {
            "issuer": iss,
            "subject": str(claims["sub"]),
            "employee": employee,
            "name": str(claims.get("name") or claims["sub"]),
            "email": str(claims.get("email") or ""),
            "department": str(claims.get("department") or ""),
            "job_title_code": title_codes[0] if title_codes else "",
            "job_title_codes": title_codes,
        }
