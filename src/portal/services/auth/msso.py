"""院网 MSSO 直连模式异步协议适配（与 AUTH_MODE=msso 保持兼容）。"""

from __future__ import annotations

from typing import Any

import httpx

from portal.core.config import Settings
from portal.services.auth.service import parse_job_title_codes
from portal.services.integrations.base import async_http_request


class MSSOError(RuntimeError):
    """MSSO 换码或用户信息获取失败。"""


def build_msso_authorize_url(settings: Settings, *, redirect_uri: str, state: str) -> str:
    appid = settings.sso_appid.strip()
    secret = settings.sso_secret.strip()
    if (
        not appid
        or not secret
        or appid.startswith("CHANGE_ME")
        or secret.startswith("CHANGE_ME")
    ):
        raise MSSOError("统一身份认证尚未配置，请填写根目录 .env 中的 SSO_APPID 和 SSO_SECRET。")
    base = settings.sso_base.strip().rstrip("/")
    return str(
        httpx.URL(f"{base}/msso/authorize").copy_merge_params(
            {"appid": appid, "redirect_url": redirect_uri, "state": state}
        )
    )


async def exchange_msso_claims(
    settings: Settings,
    *,
    code: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    base = settings.sso_base.strip().rstrip("/")

    async def _post(url: str, body: dict[str, str]) -> dict[str, Any]:
        try:
            if http_client is not None:
                resp = await http_client.post(url, json=body)
                resp.raise_for_status()
                data = resp.json()
            else:
                resp = await async_http_request(
                    method="POST",
                    url=url,
                    json_body=body,
                    timeout_seconds=8.0,
                )
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise MSSOError(f"请求院网 MSSO 失败：{exc}") from exc
        if not isinstance(data, dict):
            raise MSSOError("院网 MSSO 返回非 JSON 对象")
        return data

    token_data = await _post(
        f"{base}/msso/access_token",
        {
            "appid": settings.sso_appid.strip(),
            "secret": settings.sso_secret.strip(),
            "code": code,
            "grantType": "authorization_code",
        },
    )
    if str(token_data.get("error_code")) != "00" or not token_data.get("token"):
        raise MSSOError("院网未接受授权码")

    info = await _post(f"{base}/msso/userinfo", {"token": str(token_data["token"])})
    person_code = str(info.get("person_code") or info.get("uid") or "").strip()
    if str(info.get("error_code")) != "00" or not person_code:
        raise MSSOError("院网未返回有效人员身份")

    title_codes = parse_job_title_codes(info, fields_csv=settings.portal_job_title_fields)
    return {
        "issuer": f"{base}/msso",
        "subject": person_code,
        "employee": person_code,
        "name": str(info.get("pname") or info.get("name") or person_code),
        "email": str(info.get("email") or ""),
        "department": str(info.get("unit_name") or ""),
        "job_title_code": title_codes[0] if title_codes else "",
        "job_title_codes": title_codes,
    }
