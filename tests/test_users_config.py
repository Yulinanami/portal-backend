"""Step 4 验收测试：人员维护、隔离、末位管理员守卫、工号改绑清凭据及系统设置。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from portal.core.crypto import hash_password
from portal.db.models import User, UserAuthIdentity, UserPlatformCredential
from tests.conftest import PortalClientTuple, login_as


async def test_people_crud_guards_and_session_revision(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    async with factory() as s:
        sadmin = User(employee_no="SA01", name="超管", role_code="super_admin", status="active")
        admin1 = User(employee_no="A01", name="管一", role_code="admin", status="active")
        local_admin = User(employee_no=None, name="本地管", role_code="admin", status="active")
        s.add_all([sadmin, admin1, local_admin])
        await s.flush()
        s.add(
            UserAuthIdentity(
                user_id=admin1.id,
                auth_type="oidc",
                issuer=cfg.expected_issuer,
                subject="sub-a01",
            )
        )
        s.add(
            UserAuthIdentity(
                user_id=local_admin.id,
                auth_type="local_password",
                username="localadm",
                password_hash=hash_password("Pass#12345"),
            )
        )
        await s.commit()

    headers = await login_as(client, redis_helper, cfg, admin1)

    # 1. 新增科研员，禁止直接赋超管
    bad_role = await client.post(
        "/api/v1/admin/people",
        headers=headers,
        json={
            "code": "U001",
            "name": "张三",
            "email": "u1@lab.cn",
            "department": "作物所",
            "group": "表型组",
            "role": "超级管理员",
            "status": "启用",
        },
    )
    assert bad_role.status_code == 403

    created = await client.post(
        "/api/v1/admin/people",
        headers=headers,
        json={
            "code": "U001",
            "name": "张三",
            "email": "u1@lab.cn",
            "department": "作物所",
            "group": "表型组",
            "role": "科研人员",
            "status": "启用",
        },
    )
    assert created.status_code == 200
    u1_data = created.json()["data"]
    u1_id = int(u1_data["user_id"])
    assert created.headers["etag"] == '"1"'

    # 2. 仅为普通用户绑定下游令牌 + 会话，再只改姓名部门（应不递增 authz_revision）
    async with factory() as s:
        u1_obj = await s.get(User, u1_id)
        assert u1_obj is not None
        s.add(
            UserPlatformCredential(
                user_id=u1_id,
                platform_code="newapi",
                bound_employee_no="U001",
                bound_origin="https://llm.ai.izaas.cn",
                encrypted_secret="cipher",
            )
        )
        await s.commit()

    # 普通资料更新（不改 role/status/code）-> row_version=2, authz_revision 不变
    profile_edit = await client.patch(
        f"/api/v1/admin/people/{u1_id}",
        headers={**headers, "If-Match": '"1"'},
        json={
            "code": "U001",
            "name": "张三丰",
            "email": "u1_new@lab.cn",
            "department": "作物所",
            "group": "智能组",
            "role": "科研人员",
            "status": "启用",
        },
    )
    assert profile_edit.status_code == 200
    assert profile_edit.json()["data"]["row_version"] == 2
    async with factory() as s:
        u1_after_profile = await s.get(User, u1_id)
        assert u1_after_profile is not None and u1_after_profile.authz_revision == 1
        assert await s.scalar(
            select(UserPlatformCredential).where(UserPlatformCredential.user_id == u1_id)
        ) is not None

    # 修改工号 U001 -> U002：同事务清理 NewAPI 凭据并递增 authz_revision
    code_edit = await client.patch(
        f"/api/v1/admin/people/{u1_id}",
        headers={**headers, "If-Match": '"2"'},
        json={
            "code": "U002",
            "name": "张三丰",
            "email": "u1_new@lab.cn",
            "department": "作物所",
            "group": "智能组",
            "role": "科研人员",
            "status": "启用",
        },
    )
    assert code_edit.status_code == 200
    async with factory() as s:
        u1_after_code = await s.get(User, u1_id)
        assert u1_after_code is not None and u1_after_code.authz_revision == 2
        assert await s.scalar(
            select(UserPlatformCredential).where(UserPlatformCredential.user_id == u1_id)
        ) is None

    # 3. 验证最后可登录管理员守卫计入 local_password 管理员：
    # 现在可登录管理员有 admin1 + local_admin 共 2 个，超管用自己的身份可以把 admin1 降级
    sa_headers = await login_as(client, redis_helper, cfg, sadmin)
    demote_a1 = await client.patch(
        f"/api/v1/admin/people/{admin1.id}",
        headers={**sa_headers, "If-Match": '"1"'},
        json={
            "code": "A01",
            "name": "管一",
            "email": "",
            "department": "",
            "group": "",
            "role": "科研人员",
            "status": "启用",
        },
    )
    assert demote_a1.status_code == 200

    # 现在只剩 local_admin 1 个可登录管理员，试图停用 local_admin 必须被拦截
    last_guard = await client.patch(
        f"/api/v1/admin/people/{local_admin.id}",
        headers={**sa_headers, "If-Match": '"1"'},
        json={
            "code": "LOCAL-ADM",
            "name": "本地管",
            "email": "",
            "department": "",
            "group": "",
            "role": "系统管理员",
            "status": "停用",
        },
    )
    assert last_guard.status_code == 422

    # 4. 角色统计排除 demo_accounts=0
    roles_resp = await client.get("/api/v1/admin/roles", headers=sa_headers)
    assert roles_resp.status_code == 200
    assert roles_resp.json()["data"]["demo_accounts"] == 0


async def test_unbind_stale_identity_and_settings_cache_invalidation(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    async with factory() as s:
        admin = User(employee_no="A02", name="配置员", role_code="admin", status="active")
        stale_u = User(employee_no="S01", name="旧桥用户", role_code="researcher", status="active")
        s.add_all([admin, stale_u])
        await s.flush()
        s.add(
            UserAuthIdentity(
                user_id=stale_u.id,
                auth_type="oidc",
                issuer="http://old-bridge.test:9999",
                subject="old-sub",
            )
        )
        await s.commit()

    headers = await login_as(client, redis_helper, cfg, admin)

    # 解绑旧认证源成功
    unbind_ok = await client.post(
        f"/api/v1/admin/people/{stale_u.id}/unbind",
        headers={**headers, "If-Match": '"1"'},
    )
    assert unbind_ok.status_code == 200
    assert unbind_ok.json()["data"]["bound"] is False

    # 设置读取 + Redis 快照写入 + 修改失效 + If-Match 校验
    get_s = await client.get("/api/v1/admin/settings", headers=headers)
    assert get_s.status_code == 200
    ver = get_s.json()["data"]["row_version"]
    assert await redis_helper.get_json("portal:config:snapshot") is not None

    stale_put = await client.put(
        "/api/v1/admin/settings",
        headers={**headers, "If-Match": '"999"'},
        json={
            "endpoints": {
                "model": "https://new-llm.test",
                "agent": "https://new-dify.test",
                "compute": "https://new-aist.test",
                "bridge": "https://new-bridge.test",
            },
            "urls": {"assistant": "https://new-res.test", "data": "https://new-data.test"},
        },
    )
    assert stale_put.status_code == 409

    # 未加入部署允许白名单的新地址必须被拒绝
    disallowed_put = await client.put(
        "/api/v1/admin/settings",
        headers={**headers, "If-Match": f'"{ver}"'},
        json={
            "endpoints": {
                "model": "https://evil-llm.test",
                "agent": "https://new-dify.test",
                "compute": "https://new-aist.test",
                "bridge": "https://new-bridge.test",
            },
            "urls": {"assistant": "https://new-res.test", "data": "https://new-data.test"},
        },
    )
    assert disallowed_put.status_code == 422

    # 运维在部署配置中显式放行目标 Origin 后才允许在线切换
    cfg.allowed_credential_origins = (
        "model=https://new-llm.test,"
        "agent=https://new-dify.test,"
        "compute=https://new-aist.test,"
        "bridge=https://new-bridge.test,"
        "research=https://new-res.test,"
        "data=https://new-data.test"
    )
    ok_put = await client.put(
        "/api/v1/admin/settings",
        headers={**headers, "If-Match": f'"{ver}"'},
        json={
            "endpoints": {
                "model": "https://new-llm.test",
                "agent": "https://new-dify.test",
                "compute": "https://new-aist.test",
                "bridge": "https://new-bridge.test",
            },
            "urls": {"assistant": "https://new-res.test", "data": "https://new-data.test"},
        },
    )
    assert ok_put.status_code == 200
    body_s: dict[str, Any] = ok_put.json()["data"]
    assert body_s["endpoints"]["model"] == "https://new-llm.test"
    assert body_s["urls"]["assistant"] == "https://new-res.test"

    plats = await client.get("/api/v1/platforms", headers=headers)
    assert plats.status_code == 200
    assert len(plats.json()["data"]["items"]) == 4
