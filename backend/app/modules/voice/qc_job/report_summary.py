"""单通报告的摘要生成（``qc-report-summary`` 一次结构化模型调用 + 确定性降级）。

四条边界：

1. **非图单次调用**：模板发布版与模型档案来自登记场景 ``qc-report-summary``（ADR-0008 /
   ADR-0014），本模块不装配图，也不自己查任何模型配置；
2. **只依据当前任务材料**：输入只有任务自带的 interaction / tickets / transcript /
   recording / 规则判定与计分骨架，不越权检索知识库，不产 knowledge 范围一致性结论；
3. **失败降级不阻断**：模型异常、超时、结构化输出不合法或摘要为空时，回落确定性模板
   （整单摘要非空、改进建议汇总未通过/缺失规则），任务照常成功并回调；
4. **纯计算的报告装配留在 ``rule_scoring``**：本模块只产出 ``ReportSummaryContent``，
   写进报告由 ``apply_report_summary`` 完成，计分模块不发起模型 IO。
"""

import asyncio
import json
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.agents import SceneAssets
from app.core.agents.profiles import purpose_timeout
from app.core.clients import get_llm_client
from app.core.logger import logger
from app.modules.voice.qc_job.rule_scoring import (
    RULE_RESULT_STATUS_MISSING,
    RULE_RESULT_STATUS_SCORED,
    Assessment,
    ReportSummaryContent,
    round_score,
)
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot

#: 逐单摘要缺少工单标题时的确定性文案
DEFAULT_TICKET_SUMMARY = "未提供工单描述"
#: 降级口径的工单一致性说明
FALLBACK_TICKET_CONSISTENCY_SUMMARY = "模型摘要不可用，未生成工单一致性分析"


class TicketSummaryDraft(BaseModel):
    """逐单摘要的模型结构化结果。"""

    number: str = ""
    ai_summary: str = ""


class RiskDraft(BaseModel):
    """风险的模型结构化结果（level 只允许 low / medium / high）。"""

    name: str = ""
    type: str = ""
    level: Literal["low", "medium", "high"]


class TicketConsistencyDraft(BaseModel):
    """工单一致性结论的模型结构化结果。"""

    status: Literal["consistent", "inconsistent", "insufficient"]
    summary: str = ""


class ConsistencyCheckDraft(BaseModel):
    """工单范围一致性检查条目的模型结构化结果。"""

    id: str = ""
    name: str = ""
    score: float = 0.0
    result: str = ""
    remark: str = ""
    scope: str = "ticket"


class ReportSummaryDraft(BaseModel):
    """整单报告摘要的模型结构化输出（字段口径由模板发布版约束）。"""

    ai_summary: str
    improvement_advice: str = ""
    related_tickets: list[TicketSummaryDraft] = Field(default_factory=list)
    risks: list[RiskDraft] = Field(default_factory=list)
    ticket_consistency: TicketConsistencyDraft
    consistency_checks: list[ConsistencyCheckDraft] = Field(default_factory=list)


def _ticket_identity(ticket: dict[str, Any]) -> str:
    """子单编号：``tickets[]`` 用 ``ticket_id``，缺失返回空串。"""
    return str(ticket.get("ticket_id") or "")


def _deterministic_ticket_summary(ticket: dict[str, Any]) -> str:
    """确定性逐单摘要：优先工单标题，缺失用固定占位文案。"""
    description = str(ticket.get("short_description") or "").strip()
    return description or DEFAULT_TICKET_SUMMARY


def _rule_name_lookup(catalog: list[dict[str, Any]] | None) -> dict[str, str]:
    """规则编号 → 规则名的映射（目录缺失或规则无名称时回落 rule_id）。"""
    lookup: dict[str, str] = {}
    for rule in catalog or []:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("rule_id") or "")
        if rule_id:
            lookup[rule_id] = str(rule.get("name") or "").strip()
    return lookup


def _deterministic_overall_summary(assessment: Assessment) -> str:
    """确定性整单摘要：依据总分 / 等级 / 分类结果拼一句非空结论。"""
    if assessment.total_score is None:
        headline = f"本通质检{assessment.final_grade}"
    else:
        headline = f"本通质检得分 {assessment.total_score} 分，等级为「{assessment.final_grade}」"
    category_results = assessment.category_results or []
    if category_results:
        failed = sum(1 for item in category_results if item.get("passed") is False)
        detail = f"共 {len(category_results)} 个分类，其中 {failed} 个未达标"
    else:
        detail = "暂无有效分类结果"
    return f"{headline}；{detail}。"


def _deterministic_advice(
    rule_results: list[Any], rule_names: dict[str, str]
) -> str:
    """确定性改进建议：汇总未通过的 scored 规则与 missing 规则的名称与理由。"""
    failed: list[str] = []
    missing: list[str] = []
    for result in rule_results:
        if not isinstance(result, dict):
            continue
        rule_id = str(result.get("rule_id") or "")
        name = rule_names.get(rule_id) or rule_id or "未命名规则"
        reason = str(result.get("reason") or "").strip()
        entry = f"{name}：{reason}" if reason else name
        status = str(result.get("status") or "")
        if status == RULE_RESULT_STATUS_SCORED and result.get("passed") is False:
            failed.append(entry)
        elif status == RULE_RESULT_STATUS_MISSING:
            missing.append(entry)
    parts: list[str] = []
    if failed:
        parts.append("未通过规则：" + "；".join(failed))
    if missing:
        parts.append("缺少依据规则：" + "；".join(missing))
    return "；".join(parts)


def deterministic_report_summary(
    job: VoiceQcJobSnapshot,
    assessment: Assessment,
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> ReportSummaryContent:
    """确定性降级摘要：摘要非空、建议由未通过 / 缺失规则汇总，不发起任何模型调用。

    Args:
        job: 任务快照，取子单列表生成逐单摘要。
        assessment: 当前评定产物，取总分、等级、分类与规则结果。
        catalog: 规则目录（取规则名用于建议文案）；为空时回落 rule_id。

    Returns:
        ReportSummaryContent: 可直接交给 ``apply_report_summary`` 的确定性内容。
    """
    rule_names = _rule_name_lookup(catalog)
    raw_rule_results = assessment.report.get("rule_results")
    rule_results = raw_rule_results if isinstance(raw_rule_results, list) else []
    ticket_summaries: list[tuple[str, str]] = []
    for ticket in job.tickets or []:
        if not isinstance(ticket, dict):
            continue
        ticket_summaries.append((_ticket_identity(ticket), _deterministic_ticket_summary(ticket)))
    return ReportSummaryContent(
        ai_summary=_deterministic_overall_summary(assessment),
        improvement_advice=_deterministic_advice(rule_results, rule_names),
        ticket_summaries=tuple(ticket_summaries),
        risks=(),
        ticket_consistency={
            "status": "insufficient",
            "summary": FALLBACK_TICKET_CONSISTENCY_SUMMARY,
        },
        consistency_checks=(),
    )


def _llm_payload(
    job: VoiceQcJobSnapshot,
    assessment: Assessment,
    catalog: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """组装报告摘要的模型输入：只含当前任务已有材料与计分骨架，不含知识库检索结果。"""
    rule_names = _rule_name_lookup(catalog)
    raw_rule_results = assessment.report.get("rule_results")
    rule_results: list[dict[str, Any]] = []
    for item in raw_rule_results if isinstance(raw_rule_results, list) else []:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("rule_id") or "")
        rule_results.append(
            {
                "rule_id": rule_id,
                "name": rule_names.get(rule_id) or rule_id,
                "category_id": str(item.get("category_id") or ""),
                "status": item.get("status"),
                "awarded_score": item.get("awarded_score"),
                "passed": item.get("passed"),
                "reason": str(item.get("reason") or ""),
            }
        )
    recording = job.recording or {}
    recording_payload: dict[str, Any] = {}
    if recording:
        recording_payload = {
            key: recording.get(key)
            for key in ("call_id", "duration_sec", "format", "agent_name")
            if key in recording
        }
    return {
        "interaction": job.interaction or {},
        "tickets": [ticket for ticket in (job.tickets or []) if isinstance(ticket, dict)],
        "transcript": job.transcript or "",
        "recording": recording_payload,
        "rule_results": rule_results,
        "scoring": {
            "status": assessment.scoring_status,
            "total_score": assessment.total_score,
            "final_grade": assessment.final_grade,
            "dimension_scores": dict(assessment.dimension_scores),
            "category_results": assessment.category_results,
        },
    }


def _normalize_content(
    job: VoiceQcJobSnapshot,
    draft: ReportSummaryDraft,
) -> ReportSummaryContent:
    """把模型草稿收敛成报告摘要内容：逐单摘要按任务子单对齐，过滤非 ticket 范围条目。"""
    model_ticket_summaries: dict[str, str] = {}
    for item in draft.related_tickets:
        number = item.number.strip()
        text = item.ai_summary.strip()
        if number and text and number not in model_ticket_summaries:
            model_ticket_summaries[number] = text
    ticket_summaries: list[tuple[str, str]] = []
    for ticket in job.tickets or []:
        if not isinstance(ticket, dict):
            continue
        number = _ticket_identity(ticket)
        text = model_ticket_summaries.get(number) or _deterministic_ticket_summary(ticket)
        ticket_summaries.append((number, text))

    risks: list[dict[str, Any]] = []
    for item in draft.risks:
        name = item.name.strip()
        risk_type = item.type.strip()
        if not name and not risk_type:
            continue
        risks.append({"name": name, "type": risk_type, "level": item.level})

    consistency_checks: list[dict[str, Any]] = []
    for item in draft.consistency_checks:
        if item.scope.strip().lower() != "ticket":
            continue
        consistency_checks.append(
            {
                "id": item.id.strip(),
                "name": item.name.strip(),
                "score": round_score(float(item.score)),
                "result": item.result.strip(),
                "remark": item.remark.strip(),
                "scope": "ticket",
                "source": "ai",
            }
        )

    return ReportSummaryContent(
        ai_summary=draft.ai_summary.strip(),
        improvement_advice=draft.improvement_advice.strip(),
        ticket_summaries=tuple(ticket_summaries),
        risks=tuple(risks),
        ticket_consistency={
            "status": draft.ticket_consistency.status,
            "summary": draft.ticket_consistency.summary.strip(),
        },
        consistency_checks=tuple(consistency_checks),
    )


async def generate_report_summary(
    job: VoiceQcJobSnapshot,
    assessment: Assessment,
    assets: SceneAssets,
    system_prompt: str,
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> ReportSummaryContent:
    """一次结构化模型调用生成报告摘要；任何调用或结构异常都降级为确定性模板。

    Args:
        job: 任务只读快照，取工单、通话材料等任务自带数据。
        assessment: 当前评定产物，取计分骨架与逐规则结果。
        assets: ``qc-report-summary`` 场景资产，模型调用用其模型档案。
        system_prompt: 已按本轮 language 渲染的模板发布版正文，原样作系统消息。
        catalog: 规则目录，用于把规则名写进模型输入与降级建议。

    Returns:
        ReportSummaryContent: 模型生成并归一化后的摘要内容；失败时为确定性降级内容。
    """
    payload = _llm_payload(job, assessment, catalog)
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
    ]
    try:
        model = get_llm_client().chat_model(assets.profile).with_structured_output(
            ReportSummaryDraft
        )
        timeout = purpose_timeout(assets.profile.purpose)
        if timeout:
            verdict = await asyncio.wait_for(model.ainvoke(messages), timeout)
        else:
            verdict = await model.ainvoke(messages)
    except Exception as exc:  # noqa: BLE001 摘要失败必须降级，不阻断任务成功与回调
        logger.warning(
            "报告摘要模型调用失败，降级确定性模板：job_id={} error={}",
            job.job_id,
            exc,
        )
        return deterministic_report_summary(job, assessment, catalog=catalog)
    try:
        if not isinstance(verdict, ReportSummaryDraft):
            verdict = ReportSummaryDraft(**dict(verdict))
        if not verdict.ai_summary.strip():
            logger.warning(
                "报告摘要模型输出缺少 ai_summary，降级确定性模板：job_id={}",
                job.job_id,
            )
            return deterministic_report_summary(job, assessment, catalog=catalog)
        return _normalize_content(job, verdict)
    except Exception as exc:  # noqa: BLE001 结构不可解析同样降级
        logger.warning(
            "报告摘要模型输出结构不合法，降级确定性模板：job_id={} error={}",
            job.job_id,
            exc,
        )
        return deterministic_report_summary(job, assessment, catalog=catalog)


__all__ = [
    "ConsistencyCheckDraft",
    "DEFAULT_TICKET_SUMMARY",
    "FALLBACK_TICKET_CONSISTENCY_SUMMARY",
    "ReportSummaryDraft",
    "RiskDraft",
    "TicketConsistencyDraft",
    "TicketSummaryDraft",
    "deterministic_report_summary",
    "generate_report_summary",
]
