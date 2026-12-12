"""院内算力申请指引与常见问题阅读量计数服务。"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.models import ComputeFaqClick
from portal.schemas.aistation import (
    ComputeApplicationResponse,
    ComputeAttachmentsResponse,
    ComputeDeadlinesResponse,
    ComputeFaqClickResponse,
    ComputeFaqItemResponse,
)
from portal.services.auth.sso_platforms import PlatformSSOError, validate_http_url

FAQS: dict[str, tuple[str, str]] = {
    "status": (
        "提交后在哪里看进度？",
        "在 OA 的已办或已发起流程中找到原申请，查看当前审批节点和处理意见。",
    ),
    "time": (
        "申请多久能开通？",
        "审批与开通的时限以流程条公示为准。时限待确认时，请在 OA 查看当前办理进度。",
    ),
    "type": (
        "A、B、C 类如何选择？",
        "按 OA 中的项目分类定义填写。GPU 卡数上限分别为 A 类 8 卡、B 类 4 卡、C 类 1 卡。",
    ),
    "estimate": (
        "不知道要多少卡，怎么估？",
        "先用小样本验证显存和运行时间，再按卡数与预计实际运行小时数估算卡时。",
    ),
    "rejected": (
        "申请被驳回怎么办？",
        "阅读 OA 单据中的审批意见，按要求补齐资料。在原流程允许修改时更新后重新提交。",
    ),
    "renewal": (
        "配额即将到期怎么续？",
        "到期前在 OA 办理续用，注明原申请单号、续用原因和预计结束日期。",
    ),
    "project-number": (
        "没有项目编号怎么填？",
        "项目编号填“无”。项目名称与现有立项书或合同保持一致。",
    ),
    "review": (
        "涉及院外合作或敏感数据怎么办？",
        "在 OA 如实勾选对应事项。院外合作需要加签，涉及敏感数据需要安全审查。",
    ),
}


def _safe_url(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return validate_http_url(cleaned, "算力申请链接")
    except PlatformSSOError:
        return None


async def get_application_guidance(
    session: AsyncSession,
    *,
    settings: Settings,
) -> ComputeApplicationResponse:
    """读取算力申请指引配置与 FAQ 热度列表。"""
    rows = (
        await session.execute(
            select(ComputeFaqClick.question_id, ComputeFaqClick.click_count)
        )
    ).all()
    counts = {str(qid): int(cnt or 0) for qid, cnt in rows}
    faqs = [
        ComputeFaqItemResponse(
            id=key,
            question=question,
            answer=answer,
            clicks=counts.get(key, 0),
        )
        for key, (question, answer) in FAQS.items()
    ]
    return ComputeApplicationResponse(
        oa_url=_safe_url(settings.compute_application_oa_url),
        attachments=ComputeAttachmentsResponse(
            template=_safe_url(settings.compute_application_template_url),
            estimate=_safe_url(settings.compute_application_estimate_url),
            commitment=_safe_url(settings.compute_application_commitment_url),
        ),
        deadlines=ComputeDeadlinesResponse(
            review=settings.compute_application_review_sla.strip(),
            institute=settings.compute_application_institute_sla.strip(),
            research=settings.compute_application_research_sla.strip(),
            activate=settings.compute_application_activate_sla.strip(),
        ),
        quota=None,
        pending_applications=None,
        faqs=sorted(faqs, key=lambda item: -item.clicks),
    )


async def record_faq_click(
    session: AsyncSession,
    *,
    question_id: str,
) -> ComputeFaqClickResponse:
    """原子累加算力 FAQ 点击阅读数。"""
    if question_id not in FAQS:
        raise HTTPException(404, "未找到该问题。")

    dialect = session.get_bind().dialect.name
    values = {"question_id": question_id, "click_count": 1}
    if dialect == "sqlite":
        stmt_sq = sqlite_insert(ComputeFaqClick).values(**values)
        stmt_sq = stmt_sq.on_conflict_do_update(
            index_elements=["question_id"],
            set_={"click_count": ComputeFaqClick.click_count + 1},
        )
        await session.execute(stmt_sq)
    else:
        stmt_my = mysql_insert(ComputeFaqClick).values(**values)
        stmt_my = stmt_my.on_duplicate_key_update(
            click_count=ComputeFaqClick.click_count + 1,
        )
        await session.execute(stmt_my)
    await session.commit()

    count = await session.scalar(
        select(ComputeFaqClick.click_count).where(ComputeFaqClick.question_id == question_id)
    )
    return ComputeFaqClickResponse(id=question_id, clicks=int(count or 0))
