"""规则评分与报告装配（纯计算，无 IO）：判定结果 → 分项结果、总分 / 等级、summary 与 Report。

评分口径只在本模块定义：``exclude_not_applicable_v1`` 与旧口径的分母 / 权重差异、
等级阈值、无有效评分（Q-34）的展示口径都在这里写一份。``runner`` 只负责调用
``assemble`` 并把产物落库；``rule_judge`` 与 ``qc_report`` 共用同一套
``round_score`` / ``primary_ticket`` / ``is_not_scored`` 口径。
"""

from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.modules.voice.qc_job.model import SCORING_POLICY_EXCLUDE_NOT_APPLICABLE
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot
from app.modules.voice.qc_result.model import (
    VOICE_QC_RESULT_NOT_SCORED,
    VOICE_QC_RESULT_SCORED,
    VOICE_QC_SCORING_NOT_SCORED,
    VOICE_QC_SCORING_SCORED,
)

#: `final_grade` 硬编码阈值（见 03-数据字典 §5.4）
FINAL_GRADE_EXCELLENT = "优秀"
FINAL_GRADE_AVERAGE = "一般"
FINAL_GRADE_POOR = "较差"
#: 无有效评分的固定等级文案（Q-34）
NOT_SCORED_GRADE = "无有效评分"
FINAL_GRADE_NOT_SCORED = NOT_SCORED_GRADE
GRADE_EXCELLENT_THRESHOLD = 90.0
GRADE_AVERAGE_THRESHOLD = 70.0

#: 规则结果三态（v3 Q-34 契约化）
RULE_RESULT_STATUS_SCORED = "scored"
RULE_RESULT_STATUS_MISSING = "missing"
RULE_RESULT_STATUS_NOT_APPLICABLE = "not_applicable"
RULE_RESULT_STATUSES: tuple[str, ...] = (
    RULE_RESULT_STATUS_SCORED,
    RULE_RESULT_STATUS_MISSING,
    RULE_RESULT_STATUS_NOT_APPLICABLE,
)

#: 分类结果确定性理由（v3 聚合口径）
CATEGORY_REASON_ALL_PASSED = "规则整体执行较好"
CATEGORY_REASON_PARTIAL = "规则整体执行较好，部分内容待完善"
CATEGORY_REASON_RULE_FAILED = "部分规则未通过"
CATEGORY_REASON_ALL_MISSING = "本分类规则缺少必要业务依据"
CATEGORY_REASON_ALL_NOT_APPLICABLE = "本分类所有规则不适用"

#: 知识一致性固定口径：未接授权知识检索，恒为 insufficient，不产 knowledge 范围明细
KNOWLEDGE_CONSISTENCY_SUMMARY = "未接入授权知识检索，无法核对知识一致性"
#: 工单一致性在摘要生成前的占位口径（模型摘要填充后覆盖）
TICKET_CONSISTENCY_PENDING_SUMMARY = "尚未生成工单一致性分析"


@dataclass(frozen=True)
class Assessment:
    """一次评定的全部产物：分项结果、总分 / 等级、summary 与 Report。"""

    category_results: list[dict[str, Any]]
    dimension_scores: dict[str, float]
    total_score: float | None
    scoring_status: str
    result_status: str
    final_grade: str
    summary: dict[str, Any]
    report: dict[str, Any]


@dataclass(frozen=True)
class ReportSummaryContent:
    """报告摘要内容：模型结构化结果或确定性降级产物，由 ``apply_report_summary`` 填进报告。"""

    ai_summary: str
    improvement_advice: str = ""
    ticket_summaries: tuple[tuple[str, str], ...] = ()
    risks: tuple[dict[str, Any], ...] = ()
    ticket_consistency: dict[str, Any] = field(default_factory=dict)
    consistency_checks: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class _Scoring:
    """整单计分结果（``_score`` 的返回值，拼 ``Assessment`` 用）。"""

    dimension_scores: dict[str, float]
    total_score: float | None
    scoring_status: str
    result_status: str
    final_grade: str


def round_score(value: float) -> float:
    """两位小数四舍五入（Decimal ROUND_HALF_UP，避免二进制浮点舍入漂移）。

    Args:
        value: 尚未舍入的分数。

    Returns:
        float: 保留两位小数后的分数。
    """
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def is_not_scored(scoring_status: str | None, final_grade: str | None) -> bool:
    """是否「无有效评分」（Q-34）：计分态是 not_scored，或等级已记无有效评分。

    Args:
        scoring_status: 计分态；旧 payload 可能缺失，按 None 处理。
        final_grade: 等级文案；旧 payload 可能为空字符串。

    Returns:
        bool: 命中无有效评分口径时为 True。
    """
    return scoring_status == VOICE_QC_SCORING_NOT_SCORED or final_grade == NOT_SCORED_GRADE


def primary_ticket(tickets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """取主子单：优先 ``is_primary=True``，否则首条；无子单返回 None。

    Args:
        tickets: 任务携带的子单列表，非映射项会被跳过。

    Returns:
        dict[str, Any] | None: 主子单；没有可用子单时为 None。
    """
    usable = [ticket for ticket in tickets if isinstance(ticket, dict)]
    for ticket in usable:
        if ticket.get("is_primary") is True:
            return ticket
    return usable[0] if usable else None


def assemble(
    job: VoiceQcJobSnapshot,
    rule_results: list[dict[str, Any]],
    *,
    catalog: list[dict[str, Any]],
    rule_snapshot: dict[str, Any] | None,
    release_id: str | None,
) -> Assessment:
    """把逐规则判定结果汇成一次评定的全部产物。

    纯计算、无 IO：同一输入重复调用得到同一份结果，续跑重放与首次执行共用这条路径。

    Args:
        job: 任务快照，取 ``scoring_policy`` 与工单 / 通话材料。
        rule_results: ``judge_rules`` 产出的逐规则三态判定。
        catalog: 拍平后的冻结规则目录；分类缺少自带规则时从这里回填。
        rule_snapshot: 冻结快照；缺失时按 ``catalog`` 的 ``category_id`` 兜底分组。
        release_id: 任务实际生效的规则发布标识，原样写进报告。

    Returns:
        Assessment: 分项结果、总分 / 等级、summary 与 Report。
    """
    category_results = _category_results(
        job, rule_results, catalog=catalog, rule_snapshot=rule_snapshot
    )
    scoring = _score(job, category_results, catalog=catalog, rule_snapshot=rule_snapshot)
    summary = _build_summary(job, total_score=scoring.total_score, final_grade=scoring.final_grade)
    report = _build_report(
        job,
        rule_results=rule_results,
        category_results=category_results,
        dimension_scores=scoring.dimension_scores,
        total_score=scoring.total_score,
        scoring_status=scoring.scoring_status,
        final_grade=scoring.final_grade,
        summary=summary,
        release_id=release_id,
    )
    return Assessment(
        category_results=category_results,
        dimension_scores=scoring.dimension_scores,
        total_score=scoring.total_score,
        scoring_status=scoring.scoring_status,
        result_status=scoring.result_status,
        final_grade=scoring.final_grade,
        summary=summary,
        report=report,
    )


def apply_report_summary(assessment: Assessment, content: ReportSummaryContent) -> Assessment:
    """把摘要内容填进评定产物的 summary 与 Report（纯计算，不修改原对象、不发起 IO）。

    知识一致性固定 ``insufficient``，``consistency_checks`` 只保留 ticket 范围并强制
    ``source=ai``，不产 knowledge 范围条目。

    Args:
        assessment: ``assemble`` 产出的评定（摘要相关字段为占位）。
        content: 模型生成或确定性降级的摘要内容。

    Returns:
        Assessment: 填充了摘要、建议、逐单摘要、风险与一致性的新评定对象。
    """
    summary = dict(assessment.summary)
    summary["ai_summary"] = content.ai_summary

    report = dict(assessment.report)
    report["summary"] = summary
    report["improvement_advice"] = content.improvement_advice

    ticket_summaries = {str(number): text for number, text in content.ticket_summaries}
    related_tickets: list[dict[str, Any]] = []
    for item in report.get("related_tickets") or []:
        if not isinstance(item, dict):
            continue
        ticket_item = dict(item)
        text = ticket_summaries.get(str(ticket_item.get("number") or ""))
        if text:
            ticket_item["ai_summary"] = text
        related_tickets.append(ticket_item)
    report["related_tickets"] = related_tickets

    scoring = dict(report.get("scoring") or {})
    scoring["knowledge_consistency"] = {
        "status": "insufficient",
        "summary": KNOWLEDGE_CONSISTENCY_SUMMARY,
    }
    ticket_consistency = content.ticket_consistency or {}
    scoring["ticket_consistency"] = {
        "status": str(ticket_consistency.get("status") or "insufficient"),
        "summary": str(ticket_consistency.get("summary") or ""),
    }
    scoring["risks"] = [dict(item) for item in content.risks if isinstance(item, dict)]
    report["scoring"] = scoring

    consistency_checks: list[dict[str, Any]] = []
    for item in content.consistency_checks:
        if not isinstance(item, dict):
            continue
        if str(item.get("scope") or "ticket").strip().lower() != "ticket":
            continue
        check = dict(item)
        check["scope"] = "ticket"
        check["source"] = "ai"
        consistency_checks.append(check)
    report["consistency_checks"] = consistency_checks

    return replace(assessment, summary=summary, report=report)


def _exclude_not_applicable(job: VoiceQcJobSnapshot) -> bool:
    """整单剔除口径是否启用（缺省沿用旧口径，不自行补值）。"""
    return str(job.scoring_policy or "").strip() == SCORING_POLICY_EXCLUDE_NOT_APPLICABLE


def _number_or(value: Any, fallback: float) -> float:
    """取数值（拒绝 bool），缺失或非数值回落默认值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return float(value)


def _final_grade(score: float) -> str:
    """总分转等级：优秀 ≥ 90、一般 70–90、较差 < 70。"""
    if score >= GRADE_EXCELLENT_THRESHOLD:
        return FINAL_GRADE_EXCELLENT
    if score >= GRADE_AVERAGE_THRESHOLD:
        return FINAL_GRADE_AVERAGE
    return FINAL_GRADE_POOR


def _frozen_categories(
    rule_snapshot: dict[str, Any] | None, catalog: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """冻结快照里的分类列表（保序）；快照缺分类时按规则目录的 category_id 兜底聚合。"""
    if isinstance(rule_snapshot, dict) and isinstance(rule_snapshot.get("categories"), list):
        categories = [dict(item) for item in rule_snapshot["categories"] if isinstance(item, dict)]
        if categories:
            return categories
    grouped: dict[str, list[dict[str, Any]]] = {}
    for rule in catalog:
        if not isinstance(rule, dict):
            continue
        category_id = str(rule.get("category_id") or "")
        grouped.setdefault(category_id, []).append(rule)
    count = len(grouped) or 1
    base_weight = 100 // count
    allocated = 0
    categories = []
    for index, (category_id, rules) in enumerate(grouped.items()):
        weight = 100 - allocated if index == count - 1 else base_weight
        allocated += weight
        categories.append(
            {
                "category_id": category_id,
                "name": "",
                "weight": weight,
                "pass_score": GRADE_AVERAGE_THRESHOLD,
                "max_score": 100,
                "rules": rules,
            }
        )
    return categories


def _category_rules(
    category: dict[str, Any], catalog: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """取分类下规则（按 rule_id 去重保序）：优先冻结分类自带 rules，缺失时按目录过滤。"""
    raw = category.get("rules")
    if isinstance(raw, list) and raw:
        source = raw
    else:
        category_id = str(category.get("category_id") or "")
        source = [
            rule
            for rule in catalog
            if isinstance(rule, dict) and str(rule.get("category_id") or "") == category_id
        ]
    seen: set[str] = set()
    rules: list[dict[str, Any]] = []
    for rule in source:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("rule_id") or "")
        if rule_id in seen:
            continue
        seen.add(rule_id)
        rules.append(rule)
    return rules


def _category_results(
    job: VoiceQcJobSnapshot,
    rule_results: list[dict[str, Any]],
    *,
    catalog: list[dict[str, Any]],
    rule_snapshot: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """按冻结分类逐类聚合分类分（Σ awarded ÷ 分母规则满分 × 100）。

    ``exclude_not_applicable_v1`` 口径分母只含 scored + missing 规则；缺省旧口径分母含
    分类全部规则（not_applicable 照记 0 不剔除）。整分类无不适用外规则时分数与 passed
    为 null，由 reason 说明。
    """
    exclude_na = _exclude_not_applicable(job)
    results_by_rule: dict[str, dict[str, Any]] = {}
    for result in rule_results:
        results_by_rule.setdefault(str(result.get("rule_id") or ""), result)
    category_results: list[dict[str, Any]] = []
    for category in _frozen_categories(rule_snapshot, catalog):
        category_id = str(category.get("category_id") or "")
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for rule in _category_rules(category, catalog):
            result = results_by_rule.get(str(rule.get("rule_id") or ""))
            if result is not None:
                pairs.append((rule, result))
        scorable = [
            (rule, result)
            for rule, result in pairs
            if result.get("status") in (RULE_RESULT_STATUS_SCORED, RULE_RESULT_STATUS_MISSING)
        ]
        if not scorable:
            category_results.append(
                {
                    "category_id": category_id,
                    "score": None,
                    "passed": None,
                    "reason": CATEGORY_REASON_ALL_NOT_APPLICABLE,
                    "status": RULE_RESULT_STATUS_NOT_APPLICABLE,
                }
            )
            continue
        scored = [
            (rule, result)
            for rule, result in scorable
            if result.get("status") == RULE_RESULT_STATUS_SCORED
        ]
        has_missing = any(
            result.get("status") == RULE_RESULT_STATUS_MISSING for _, result in scorable
        )
        has_not_applicable = any(
            result.get("status") == RULE_RESULT_STATUS_NOT_APPLICABLE for _, result in pairs
        )
        denominator = scorable if exclude_na else pairs
        max_total = sum(_number_or(rule.get("max_score"), 100.0) for rule, _ in denominator)
        awarded_total = sum(_number_or(result.get("awarded_score"), 0.0) for _, result in scored)
        score = round_score(awarded_total / max_total * 100) if max_total > 0 else 0.0
        pass_score = _number_or(category.get("pass_score"), GRADE_AVERAGE_THRESHOLD)
        if scored:
            status = RULE_RESULT_STATUS_SCORED
        else:
            status = RULE_RESULT_STATUS_MISSING
        if not scored:
            reason = CATEGORY_REASON_ALL_MISSING
        elif any(result.get("passed") is False for _, result in scored):
            reason = CATEGORY_REASON_RULE_FAILED
        elif has_missing or has_not_applicable:
            reason = CATEGORY_REASON_PARTIAL
        else:
            reason = CATEGORY_REASON_ALL_PASSED
        category_results.append(
            {
                "category_id": category_id,
                "score": score,
                "passed": score >= pass_score,
                "reason": reason,
                "status": status,
            }
        )
    return category_results


def _score(
    job: VoiceQcJobSnapshot,
    category_results: list[dict[str, Any]],
    *,
    catalog: list[dict[str, Any]],
    rule_snapshot: dict[str, Any] | None,
) -> _Scoring:
    """按分类结果算总分 / 等级 / 维度分；无有效分类时整单 not_scored。

    ``exclude_not_applicable_v1`` 剔除整分类不适用并让剩余有效分类按权重归一化；缺省旧
    口径不剔除不归一化（权重除以 100 累加，不适用分类贡献 0）。
    """
    categories_by_id = {
        str(item.get("category_id") or ""): item
        for item in _frozen_categories(rule_snapshot, catalog)
    }
    exclude_na = _exclude_not_applicable(job)
    valid: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for result in category_results:
        if result.get("status") == RULE_RESULT_STATUS_NOT_APPLICABLE:
            continue
        score = result.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        category = categories_by_id.get(str(result.get("category_id") or ""), {})
        valid.append((category, result))
    if not valid:
        return _Scoring(
            dimension_scores={},
            total_score=None,
            scoring_status=VOICE_QC_SCORING_NOT_SCORED,
            result_status=VOICE_QC_RESULT_NOT_SCORED,
            final_grade=FINAL_GRADE_NOT_SCORED,
        )
    dimension_scores: dict[str, float] = {}
    weighted_sum = 0.0
    weight_sum = 0.0
    for category, result in valid:
        score = float(result.get("score") or 0.0)
        name = str(category.get("name") or result.get("category_id") or "")
        dimension_scores[name] = score
        weight = _number_or(category.get("weight"), 0.0)
        weighted_sum += score * weight
        weight_sum += weight
    if exclude_na:
        if weight_sum > 0:
            total = weighted_sum / weight_sum
        else:
            total = sum(float(result.get("score") or 0.0) for _, result in valid) / len(valid)
    else:
        total = weighted_sum / 100
    total_score = round_score(total)
    return _Scoring(
        dimension_scores=dimension_scores,
        total_score=total_score,
        scoring_status=VOICE_QC_SCORING_SCORED,
        result_status=VOICE_QC_RESULT_SCORED,
        final_grade=_final_grade(total_score),
    )


def _agent_name_of(
    interaction: dict[str, Any], primary: dict[str, Any] | None, recording: dict[str, Any]
) -> str:
    """座席显示名：工单 assigned_to → interaction.assigned_id → recording.agent_name。"""
    return str(
        (primary or {}).get("assigned_to")
        or interaction.get("assigned_id")
        or recording.get("agent_name")
        or ""
    )


def _build_summary(
    job: VoiceQcJobSnapshot,
    *,
    total_score: float | None,
    final_grade: str,
) -> dict[str, Any]:
    """拼 summary（无子单时省略 work_order_ticket 键，见 Q-27）。"""
    interaction = job.interaction or {}
    tickets = job.tickets or []
    primary = primary_ticket(tickets)
    recording = job.recording or {}
    context = job.assignment_context[0] if job.assignment_context else {}
    summary: dict[str, Any] = {}
    if primary is not None:
        summary["work_order_ticket"] = primary.get("ticket_id") or interaction.get("ticket_id") or ""
    summary["agent_name"] = _agent_name_of(interaction, primary, recording)
    summary["team_name"] = str(context.get("team_name") or "")
    summary["channel"] = str(
        interaction.get("contact_type") or (primary or {}).get("contact_type") or ""
    )
    summary["ticket_type"] = str(
        (primary or {}).get("ticket_type") or interaction.get("ticket_type") or "Interaction"
    )
    summary["short_description"] = str(
        (primary or {}).get("short_description") or interaction.get("short_description") or ""
    )
    summary["ai_summary"] = ""
    summary["interaction_id"] = job.interaction_id
    summary["total_score"] = total_score
    summary["final_grade"] = final_grade
    return summary


def _build_report(
    job: VoiceQcJobSnapshot,
    *,
    rule_results: list[dict[str, Any]],
    category_results: list[dict[str, Any]],
    dimension_scores: dict[str, float],
    total_score: float | None,
    scoring_status: str,
    final_grade: str,
    summary: dict[str, Any],
    release_id: str | None,
) -> dict[str, Any]:
    """装配 qc03 回调里的 Report 对象（v3 4.0 骨架；票 02 只求形状合法）。"""
    interaction = dict(job.interaction or {})
    tickets = job.tickets or []
    primary = primary_ticket(tickets)
    recording = job.recording or {}
    call_id = job.call_id
    if not call_id and recording.get("call_id") is not None:
        call_id = str(recording.get("call_id"))
    agent_name = str(summary.get("agent_name") or "")
    channel = str(summary.get("channel") or "")
    duration_seconds = int(recording.get("duration_sec") or 0)
    if recording:
        recording_payload: dict[str, Any] = {
            "id": recording.get("call_id") or call_id,
            "call_id": call_id,
            "url": recording.get("url"),
            "duration_seconds": duration_seconds,
        }
    else:
        recording_payload = {}
    if primary is not None:
        work_order = {
            **dict(primary),
            "external_ticket_id": primary.get("ticket_id"),
            "agent_name": agent_name,
            "channel": channel,
        }
        work_order_detail: dict[str, Any] = {
            "interaction": interaction,
            "primary_ticket": dict(primary),
        }
    else:
        work_order = {
            **interaction,
            "external_ticket_id": job.interaction_id,
            "agent_name": agent_name,
            "channel": channel,
        }
        work_order_detail = {"interaction": interaction}
    related_tickets = [
        {
            "number": ticket.get("ticket_id"),
            "short_description": ticket.get("short_description") or "",
            "ai_summary": "",
            "detail": dict(ticket),
        }
        for ticket in tickets
    ]
    return {
        "schema_version": "4.0",
        "result_id": job.result_id,
        "job_id": job.job_id,
        "batch_id": job.batch_id,
        "interaction_id": job.interaction_id,
        "call_id": call_id,
        "status": "completed",
        "is_mock": False,
        "summary": summary,
        "transcript_segments": [],
        "recording": recording_payload,
        "related_tickets": related_tickets,
        "work_order": work_order,
        "work_order_detail": work_order_detail,
        "call_record": {
            "external_call_id": (recording.get("call_id") or call_id) if recording else call_id,
            "agent_name": agent_name,
            "channel": channel,
            "duration_seconds": duration_seconds,
        },
        "improvement_advice": "",
        "scoring": {
            "knowledge_consistency": {
                "status": "insufficient",
                "summary": KNOWLEDGE_CONSISTENCY_SUMMARY,
            },
            "ticket_consistency": {
                "status": "insufficient",
                "summary": TICKET_CONSISTENCY_PENDING_SUMMARY,
            },
            "risks": [],
            "total_score": total_score,
            "ai_score": total_score,
            "final_grade": final_grade,
            "dimension_scores": dict(dimension_scores),
            "status": scoring_status,
        },
        "consistency_checks": [],
        "rule_release_id": release_id,
        "score_owner": "ai",
        "scoring_model": "category_rule",
        "rule_results": rule_results,
        "category_results": category_results,
    }
