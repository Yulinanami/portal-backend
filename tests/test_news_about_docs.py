"""Step 4 验收测试：新闻状态机/栏目行锁/Volume魔数校验、中心概况及文档不可变元信息与导入导出。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta
from pathlib import Path

from portal.core.db import CST
from portal.db.models import User
from tests.conftest import PortalClientTuple, login_as

# 1x1 最小合法 PNG 字节流
_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00"
    b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


async def test_news_lifecycle_category_guard_and_volume_magic_assets(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    # 未登录读上下文返回 200 signed_in=False
    ctx_anon = await client.get("/api/v1/news/context")
    assert ctx_anon.status_code == 200
    assert ctx_anon.json()["data"] == {"signed_in": False, "can_edit": False, "csrf_token": ""}

    async with factory() as s:
        admin = User(employee_no="N01", name="编辑管理员", role_code="admin", status="active")
        s.add(admin)
        await s.commit()
    headers = await login_as(client, redis_helper, cfg, admin)

    # 1. 二进制魔数校验：伪造 PNG 头必须拒之门外
    fake_upload = await client.post(
        "/api/v1/admin/news/assets",
        headers=headers,
        json={
            "mime": "image/png",
            "data_base64": base64.b64encode(b"NOT_A_REAL_PNG_FILE").decode("ascii"),
        },
    )
    assert fake_upload.status_code == 400

    # 合法 PNG 落入 Volume 目录且重复上传秒传去重
    real_b64 = base64.b64encode(_VALID_PNG).decode("ascii")
    up1 = await client.post(
        "/api/v1/admin/news/assets",
        headers=headers,
        json={"mime": "image/png", "data_base64": real_b64},
    )
    assert up1.status_code == 200
    asset_id = up1.json()["data"]["id"]
    assert up1.json()["data"]["deduped"] is False

    up2 = await client.post(
        "/api/v1/admin/news/assets",
        headers=headers,
        json={"mime": "image/png", "data_base64": real_b64},
    )
    assert up2.status_code == 200 and up2.json()["data"]["deduped"] is True

    # 管理员可读未绑定素材（private, no-store），支持 ETag 304；未登录/普通用户不可见（S09）
    img = await client.get(f"/api/v1/news/assets/{asset_id}")
    assert img.status_code == 200 and img.content == _VALID_PNG
    assert "no-store" in img.headers["cache-control"]
    etag = img.headers["etag"]
    img_304 = await client.get(f"/api/v1/news/assets/{asset_id}", headers={"If-None-Match": etag})
    assert img_304.status_code == 304
    pngs = await asyncio.to_thread(lambda: list(Path(cfg.news_assets_dir).rglob("*.png")))
    assert len(pngs) == 1

    # 未登录访问草稿/未绑定图片必须被拒绝 (404)
    import httpx

    async with httpx.AsyncClient(
        transport=client._transport,
        base_url=str(client.base_url),
    ) as anon_client:
        anon_hidden = await anon_client.get(f"/api/v1/news/assets/{asset_id}")
        assert anon_hidden.status_code == 404

    # 2. 创建草稿、自动提取摘要（120字截断加…）、校验状态机 draft -> offline 被拒
    long_body = "```python\ncode=1\n```\n| col |\n| --- |\n| x |\n\n# 标题\n" + ("农" * 130)
    draft_resp = await client.post(
        "/api/v1/admin/news",
        headers=headers,
        json={
            "title": "农业智能体发布",
            "category_code": "notice",
            "body_markdown": long_body,
            "cover_asset_id": asset_id,
            "status": "draft",
        },
    )
    assert draft_resp.status_code == 200
    article = draft_resp.json()["data"]
    assert len(article["summary"]) == 121 and article["summary"].endswith("…")

    # 再上传一张仅放进正文 Markdown 的图片，验证未发布前匿名不可读 + 删除时被正文引用拦截 (409)
    body_png = _VALID_PNG + b"\x00"
    up_body = await client.post(
        "/api/v1/admin/news/assets",
        headers=headers,
        json={"mime": "image/png", "data_base64": base64.b64encode(body_png).decode("ascii")},
    )
    assert up_body.status_code == 200
    body_asset_id = up_body.json()["data"]["id"]
    body_with_img = f"{long_body}\n\n![正文图](/api/v1/news/assets/{body_asset_id})"
    draft_upd = await client.put(
        f"/api/v1/admin/news/{article['id']}",
        headers={**headers, "If-Match": '"1"'},
        json={
            "title": "农业智能体发布",
            "category_code": "notice",
            "body_markdown": body_with_img,
            "cover_asset_id": asset_id,
        },
    )
    assert draft_upd.status_code == 200

    del_body_used = await client.delete(
        f"/api/v1/admin/news/assets/{body_asset_id}", headers=headers
    )
    assert del_body_used.status_code == 409

    # 缺 If-Match 报 428
    no_etag = await client.patch(
        f"/api/v1/admin/news/{article['id']}/status",
        headers=headers,
        json={"status": "published"},
    )
    assert no_etag.status_code == 428

    # draft -> offline 报 400
    bad_trans = await client.patch(
        f"/api/v1/admin/news/{article['id']}/status",
        headers={**headers, "If-Match": '"2"'},
        json={"status": "offline"},
    )
    assert bad_trans.status_code == 400

    # draft -> published 成功，公开可读（含封面与正文配图）
    pub = await client.patch(
        f"/api/v1/admin/news/{article['id']}/status",
        headers={**headers, "If-Match": '"2"'},
        json={"status": "published"},
    )
    assert pub.status_code == 200
    pub_list = await client.get("/api/v1/news")
    assert pub_list.status_code == 200 and pub_list.json()["data"]["total"] == 1

    async with httpx.AsyncClient(
        transport=client._transport,
        base_url=str(client.base_url),
    ) as anon_client:
        pub_cover = await anon_client.get(f"/api/v1/news/assets/{asset_id}")
        assert pub_cover.status_code == 200
        assert "immutable" not in pub_cover.headers["cache-control"]
        assert "max-age=60" in pub_cover.headers["cache-control"]
        pub_body = await anon_client.get(f"/api/v1/news/assets/{body_asset_id}")
        assert pub_body.status_code == 200 and pub_body.content == body_png

        # 定时发布与隐藏栏目的图片均不得提前对匿名用户公开（S09）
        sched_png = _VALID_PNG + b"\x01"
        up_sched = await client.post(
            "/api/v1/admin/news/assets",
            headers=headers,
            json={"mime": "image/png", "data_base64": base64.b64encode(sched_png).decode("ascii")},
        )
        sched_asset_id = up_sched.json()["data"]["id"]
        future_ts = (datetime.now(CST) + timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        sched_art = await client.post(
            "/api/v1/admin/news",
            headers=headers,
            json={
                "title": "定时新闻",
                "category_code": "notice",
                "body_markdown": f"![定时](/api/v1/news/assets/{sched_asset_id})",
                "status": "published",
                "published_at": future_ts,
            },
        )
        assert sched_art.status_code == 200
        assert (await anon_client.get(f"/api/v1/news/assets/{sched_asset_id}")).status_code == 404

        vis_png = _VALID_PNG + b"\x02"
        up_vis = await client.post(
            "/api/v1/admin/news/assets",
            headers=headers,
            json={"mime": "image/png", "data_base64": base64.b64encode(vis_png).decode("ascii")},
        )
        vis_asset_id = up_vis.json()["data"]["id"]
        vis_art = await client.post(
            "/api/v1/admin/news",
            headers=headers,
            json={
                "title": "隐藏栏目测试",
                "category_code": "notice",
                "body_markdown": "内容",
                "cover_asset_id": vis_asset_id,
                "status": "published",
            },
        )
        assert vis_art.status_code == 200
        assert (await anon_client.get(f"/api/v1/news/assets/{vis_asset_id}")).status_code == 200

    # 3. 最后一个可见栏目保护：依次隐藏前 3 个可见栏目可成功，再隐藏最后一个必须 409
    cats_resp = await client.get("/api/v1/admin/news/categories", headers=headers)
    cats = cats_resp.json()["data"]["items"]
    notice_cat = next(c for c in cats if c["code"] == "notice")
    other_cats = [c for c in cats if c["code"] != "notice"]
    last_cat = other_cats[-1]

    hide_notice = await client.put(
        f"/api/v1/admin/news/categories/{notice_cat['id']}",
        headers={**headers, "If-Match": f'"{notice_cat["row_version"]}"'},
        json={"name": "公告", "sort_order": 10, "is_visible": 0},
    )
    assert hide_notice.status_code == 200
    async with httpx.AsyncClient(
        transport=client._transport,
        base_url=str(client.base_url),
    ) as anon_client:
        assert (await anon_client.get(f"/api/v1/news/assets/{vis_asset_id}")).status_code == 404

    for extra_cat in other_cats[:-1]:
        hide_extra = await client.put(
            f"/api/v1/admin/news/categories/{extra_cat['id']}",
            headers={**headers, "If-Match": f'"{extra_cat["row_version"]}"'},
            json={
                "name": extra_cat["name"],
                "sort_order": extra_cat["sort_order"],
                "is_visible": 0,
            },
        )
        assert hide_extra.status_code == 200

    hide_last = await client.put(
        f"/api/v1/admin/news/categories/{last_cat['id']}",
        headers={**headers, "If-Match": f'"{last_cat["row_version"]}"'},
        json={"name": last_cat["name"], "sort_order": last_cat["sort_order"], "is_visible": 0},
    )
    assert hide_last.status_code == 409


async def test_about_and_documents_immutability_and_export_import(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    about = await client.get("/api/v1/about")
    assert about.status_code == 200
    assert "3.8 PFLOPS" in about.json()["data"]["intro_markdown"]
    assert "孔德栋" in about.json()["data"]["org_markdown"]

    async with factory() as s:
        admin = User(employee_no="D01", name="文档员", role_code="admin", status="active")
        s.add(admin)
        await s.commit()
    headers = await login_as(client, redis_helper, cfg, admin)

    # PUT /about 输入由 Pydantic 校验 + 乐观锁生效
    bad_blank = await client.put(
        "/api/v1/admin/about",
        headers={**headers, "If-Match": '"1"'},
        json={"intro_markdown": "   ", "org_markdown": "x"},
    )
    assert bad_blank.status_code == 422

    bad_long = await client.put(
        "/api/v1/admin/about",
        headers={**headers, "If-Match": '"1"'},
        json={"intro_markdown": "a" * 20_001, "org_markdown": ""},
    )
    assert bad_long.status_code == 422

    upd_about = await client.put(
        "/api/v1/admin/about",
        headers={**headers, "If-Match": '"1"'},
        json={"intro_markdown": "新版简介内容", "org_markdown": "新版架构"},
    )
    assert upd_about.status_code == 200
    assert upd_about.json()["data"]["row_version"] == 2

    # 创建文档 -> PUT 修改尝试改 title/module/kind 时保持不可变 -> export -> import 闭环
    c_doc = await client.post(
        "/api/v1/admin/documents",
        headers=headers,
        json={
            "id": "model-api",
            "module": "model",
            "title": "模型接入指引",
            "kind": "接入文档",
            "markdown": "# v1",
            "refs": "ref-1",
        },
    )
    assert c_doc.status_code == 200

    u_doc = await client.put(
        "/api/v1/admin/documents/model-api",
        headers={**headers, "If-Match": '"1"'},
        json={
            "id": "model-api",
            "module": "compute",
            "title": "试图篡改标题",
            "kind": "操作指南",
            "markdown": "# v2 内容",
            "refs": "ref-2",
        },
    )
    assert u_doc.status_code == 200
    d_body = u_doc.json()["data"]
    assert d_body["title"] == "模型接入指引"
    assert d_body["module"] == "model"
    assert d_body["kind"] == "接入文档"
    assert d_body["markdown"] == "# v2 内容"

    exp = await client.get("/api/v1/admin/documents/export", headers=headers)
    assert exp.status_code == 200
    exported = exp.json()
    assert exported["schema_version"] == 1

    # 原样导出修改后导入校验恢复成功
    exported["documents"][0]["markdown"] = "# v3 导入恢复"
    imp = await client.post(
        "/api/v1/admin/documents/import",
        headers={**headers, "If-Match": f'"{exported["library_revision"]}"'},
        json=exported,
    )
    assert imp.status_code == 200
    assert imp.json()["data"]["documents"][0]["markdown"] == "# v3 导入恢复"


async def test_news_fromisoformat_icontains_and_import_validation(
    portal_client: PortalClientTuple,
) -> None:
    """验证新闻 fromisoformat、icontains 通配符转义与 DocumentImportIn 去重校验。"""
    import pytest
    from fastapi import HTTPException

    from portal.modules.news.service import parse_cst_time

    assert parse_cst_time("2026-05-01") == datetime(2026, 4, 30, 16, 0)
    assert parse_cst_time("2026-05-01 12:30") == datetime(2026, 5, 1, 4, 30)
    assert parse_cst_time("2026-05-01T12:30:45") == datetime(2026, 5, 1, 4, 30, 45)
    assert parse_cst_time("2026-05-01T12:30:45+08:00") == datetime(2026, 5, 1, 4, 30, 45)
    with pytest.raises(HTTPException) as bad_time:
        parse_cst_time("2026/05/01")
    assert bad_time.value.status_code == 400

    client, factory, cfg, redis_helper = portal_client
    async with factory() as s:
        admin = User(employee_no="N02", name="新闻检索员", role_code="admin", status="active")
        s.add(admin)
        await s.commit()
    headers = await login_as(client, redis_helper, cfg, admin)

    created = await client.post(
        "/api/v1/admin/news",
        headers=headers,
        json={
            "title": "秋粮遥感监测快讯",
            "category_code": "notice",
            "body_markdown": "正文示例内容",
            "status": "draft",
        },
    )
    assert created.status_code == 200

    pct = await client.get("/api/v1/admin/news", params={"q": "%"}, headers=headers)
    assert pct.status_code == 200
    assert pct.json()["data"]["total"] == 0

    hit = await client.get("/api/v1/admin/news", params={"q": "遥感监测"}, headers=headers)
    assert hit.status_code == 200
    assert hit.json()["data"]["total"] == 1

    dup_import = await client.post(
        "/api/v1/admin/documents/import",
        headers={**headers, "If-Match": '"1"'},
        json={
            "schema_version": 1,
            "documents": [
                {
                    "id": "dup-doc",
                    "module": "compute",
                    "title": "文档一",
                    "kind": "操作指南",
                    "markdown": "# a",
                },
                {
                    "id": "dup-doc",
                    "module": "compute",
                    "title": "文档二",
                    "kind": "操作指南",
                    "markdown": "# b",
                },
            ],
        },
    )
    assert dup_import.status_code == 422

