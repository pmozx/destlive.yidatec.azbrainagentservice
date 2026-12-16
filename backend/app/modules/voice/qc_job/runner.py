"""语音质检八步执行流水线（ADR-0014：手写 qc_step 台账 + 顺序驱动，不引入 StateGraph）。

三条硬边界：

1. 每步进入时在 ``sbp_ai_voice_qc_step`` 建一行 ``running``，退出时带 ``attempt`` 乐观锁回写终态；
2. 规则判定走 ``qc-rule-judge`` 场景注入缝（S3）取模板发布版，规则目录与选版冻结见 ``rule_catalog.py``；
3. 出站回调只经 ``core/clients/gsi_contract.py``（ADR-0013），本模块负责落 ``qc_callback_ledger``。
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.core.agents import SCENE_QC_RULE_JUDGE, get_agent_runtime
from app.core.clients import gsi_contract
from app.core.database import async_session_factory
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.modules.voice.qc_callback_ledger.crud import VoiceQcCallbackLedgerCRUD
from app.modules.voice.qc_callback_ledger.model import (
    CALLBACK_KIND_ACCEPTED,
    CALLBACK_KIND_FAILED,
    CALLBACK_KIND_RUNNING,
    CALLBACK_KIND_SUCCEEDED,
    CALLBACK_STATUS_EXHAUSTED,
    CALLBACK_STATUS_FAILED,
    CALLBACK_STATUS_SUCCEEDED,
)
from app.modules.voice.qc_callback_ledger.schema import VoiceQcCallbackLedgerCreateSchema
from app.modules.voice.qc_job.model import VOICE_QC_JOB_FAILED, VOICE_QC_JOB_SUCCEEDED
from app.modules.voice.qc_job.rule_catalog import (
    RuleCatalogError,
    build_rule_snapshot,
    fetch_rule_catalog,
)
from app.modules.voice.qc_job.rule_judge import RuleJudgeError, judge_rules
from app.modules.voice.qc_job.service import VoiceQcJobService, VoiceQcJobSnapshot
from app.modules.voice.qc_report.crud import VoiceQcReportCRUD
from app.modules.voice.qc_report.schema import VoiceQcReportCreateSchema
from app.modules.voice.qc_result.crud import VoiceQcResultCRUD
from app.modules.voice.qc_result.model import (
    VOICE_QC_RESULT_NOT_SCORED,
    VOICE_QC_RESULT_SCORED,
    VOICE_QC_SCORING_NOT_SCORED,
    VOICE_QC_SCORING_SCORED,
)
from app.modules.voice.qc_step.schema import VoiceQcStepCreateSchema
from app.modules.voice.qc_step.crud import VoiceQcStepCRUD
from app.modules.voice.qc_step.model import (
    FATAL_STEPS,
    STEP_AGGREGATE,
    STEP_ASR,
    STEP_BUILD_REPORT,
    STEP_DISPATCH_CALLBACK,
    STEP_FAILED,
    STEP_FETCH_RECORDING,
    STEP_GET_RULE_CATALOG,
    STEP_JUDGE_RULES,
    STEP_SELECT_RELEASE,
    STEP_SKIPPED,
    STEP_SUCCEEDED,
    VOICE_QC_STEPS,
)

JOB_SERVICE = VoiceQcJobService()

#: 本进程正在续跑的任务 ID（挡住本进程并发/重叠的启动清扫重复认领）
_RESUMING_JOB_IDS: set[str] = set()

#: `final_grade` 硬编码阈值（见 03-数据字典 §5.4）
FINAL_GRADE_EXCELLENT = "优秀"
FINAL_GRADE_AVERAGE = "一般"
FINAL_GRADE_POOR = "较差"
FINAL_GRADE_NOT_SCORED = "无有效评分"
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

#: 整单剔除口径（缺省沿用旧口径，不自行补值）
SCORING_POLICY_EXCLUDE_NOT_APPLICABLE_V1 = "exclude_not_applicable_v1"

#: 分类结果确定性理由（v3 聚合口径）
CATEGORY_REASON_ALL_PASSED = "规则整体执行较好"
CATEGORY_REASON_PARTIAL = "规则整体执行较好，部分内容待完善"
CATEGORY_REASON_RULE_FAILED = "部分规则未通过"
CATEGORY_REASON_ALL_MISSING = "本分类规则缺少必要业务依据"
CATEGORY_REASON_ALL_NOT_APPLICABLE = "本分类所有规则不适用"

DEFAULT_FAILURE_CODE = "INTERNAL_ERROR"
DEFAULT_FAILURE_MESSAGE = "服务内部错误，请稍后重试"
#: 每步失败时的兜底任务级失败码（v3 码表）
STEP_DEFAULT_FAILURES: dict[str, tuple[str, str]] = {
    STEP_GET_RULE_CATALOG: ("RULE_CATALOG_UNAVAILABLE", "规则目录暂不可用，请稍后重试"),
    STEP_SELECT_RELEASE: ("RULE_RELEASE_NOT_FOUND", "预选规则版本不存在"),
    STEP_JUDGE_RULES: ("LLM_FAILED", "规则执行失败：模型服务不可用"),
}

#: 终态回调失败后的重试等待序列（秒）：初始发送后最多再重试 3 次
CALLBACK_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (10, 60, 300)


async def wait_callback_backoff(seconds: float) -> None:
    """回调重试退避等待（测试注入缝：单测替换本函数收集秒数，不做真实 sleep）。

    Args:
        seconds: 本次重试前需等待的秒数。
    """
    await asyncio.sleep(seconds)



class _StepFailure(Exception):
    """步骤内部抛出的任务级失败：携带 v3 失败码与对外中文说明。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _RunState:
    """一轮执行的上下文状态（步骤间只通过它传递结果）。"""

    job: VoiceQcJobSnapshot
    catalog: list[dict[str, Any]] = field(default_factory=list)
    catalog_document: dict[str, Any] | None = None
    rule_snapshot: dict[str, Any] | None = None
    release_id: str | None = None
    rule_results: list[dict[str, Any]] = field(default_factory=list)
    category_results: list[dict[str, Any]] = field(default_factory=list)
    dimension_scores: dict[str, float] = field(default_factory=dict)
    total_score: float | None = None
    scoring_status: str = VOICE_QC_SCORING_NOT_SCORED
    result_status: str = VOICE_QC_RESULT_NOT_SCORED
    final_grade: str = FINAL_GRADE_NOT_SCORED
    summary: dict[str, Any] = field(default_factory=dict)
    report_payload: dict[str, Any] = field(default_factory=dict)


def _failure_of(exc: Exception, step: str) -> tuple[str, str]:
    """把步骤异常归一为（任务级失败码, 对外中文说明），不外泄内部地址与响应原文。

    Args:
        exc: 捕获到的异常。
        step: 当前步骤名，决定兜底失败码。

    Returns:
        tuple[str, str]: 失败码与失败说明。
    """
    default_code, default_message = STEP_DEFAULT_FAILURES.get(
        step, (DEFAULT_FAILURE_CODE, DEFAULT_FAILURE_MESSAGE)
    )
    if isinstance(exc, _StepFailure):
        return exc.code, exc.message
    if isinstance(exc, RuleCatalogError):
        return exc.code, exc.message
    if isinstance(exc, RuleJudgeError):
        return exc.code, exc.message
    if isinstance(exc, CustomException):
        return default_code, exc.msg
    if isinstance(exc, gsi_contract.GsiContractError):
        return default_code, default_message
    detail = str(exc).strip()
    message = f"{type(exc).__name__}: {detail}" if detail else default_message
    return default_code, message


async def _finish_step(job: VoiceQcJobSnapshot, step: str, outcome: dict[str, Any]) -> None:
    """带 attempt 乐观锁回写一步台账终态。"""
    async with async_session_factory() as session, session.begin():
        updated = await VoiceQcStepCRUD(session).finish_if_attempt(
            job_id=job.job_id,
            attempt=job.attempt,
            step=step,
            values={
                "status": outcome["status"],
                "output": outcome["output"],
                "error_code": outcome["error_code"],
                "error_message": outcome["error_message"],
                "finished_time": datetime.now(UTC),
            },
        )
    if not updated:
        logger.warning(
            "qc_step 乐观锁回写未命中：job_id={} attempt={} step={}",
            job.job_id,
            job.attempt,
            step,
        )


@asynccontextmanager
async def _track_step(job: VoiceQcJobSnapshot, step: str, seq: int) -> AsyncIterator[dict[str, Any]]:
    """登记一步开始（running），正常或异常退出都回写该步终态。

    Args:
        job: 任务快照（取 job_id 与 attempt）。
        step: 八步枚举之一。
        seq: 步骤序号。

    Returns:
        AsyncIterator[dict[str, Any]]: 可写的步骤产出字典（status / output / error_code / error_message）。
    """
    async with async_session_factory() as session, session.begin():
        await VoiceQcStepCRUD(session).create(
            VoiceQcStepCreateSchema(job_id=job.job_id, attempt=job.attempt, step=step, seq=seq)
        )
    outcome: dict[str, Any] = {
        "status": STEP_SUCCEEDED,
        "output": None,
        "error_code": None,
        "error_message": None,
    }
    try:
        yield outcome
    except Exception as exc:
        error_code, error_message = _failure_of(exc, step)
        outcome["status"] = STEP_FAILED
        outcome["error_code"] = error_code
        outcome["error_message"] = error_message
        await _finish_step(job, step, outcome)
        raise
    await _finish_step(job, step, outcome)


def _frozen_snapshot_rules(snapshot: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """取冻结快照里的平铺规则；快照缺失或规则为空返回 None（需要重新拉取目录）。"""
    if not isinstance(snapshot, dict):
        return None
    rules = snapshot.get("rules")
    if not isinstance(rules, list):
        return None
    frozen = [dict(rule) for rule in rules if isinstance(rule, dict)]
    return frozen or None


def _round2(value: float) -> float:
    """两位小数四舍五入（Decimal ROUND_HALF_UP，与规则判定口径一致）。"""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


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


def _frozen_categories(state: _RunState) -> list[dict[str, Any]]:
    """冻结快照里的分类列表（保序）；快照缺分类时按规则目录的 category_id 兜底聚合。"""
    snapshot = state.rule_snapshot
    if isinstance(snapshot, dict) and isinstance(snapshot.get("categories"), list):
        categories = [dict(item) for item in snapshot["categories"] if isinstance(item, dict)]
        if categories:
            return categories
    grouped: dict[str, list[dict[str, Any]]] = {}
    for rule in state.catalog:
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


def _category_results(state: _RunState) -> list[dict[str, Any]]:
    """按冻结分类逐类聚合分类分（Σ awarded ÷ 分母规则满分 × 100）。

    ``exclude_not_applicable_v1`` 口径分母只含 scored + missing 规则；缺省旧口径分母含
    分类全部规则（not_applicable 照记 0 不剔除）。整分类无不适用外规则时分数与 passed
    为 null，由 reason 说明。
    """
    exclude_na = (
        str(state.job.scoring_policy or "").strip() == SCORING_POLICY_EXCLUDE_NOT_APPLICABLE_V1
    )
    results_by_rule: dict[str, dict[str, Any]] = {}
    for result in state.rule_results:
        results_by_rule.setdefault(str(result.get("rule_id") or ""), result)
    category_results: list[dict[str, Any]] = []
    for category in _frozen_categories(state):
        category_id = str(category.get("category_id") or "")
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for rule in _category_rules(category, state.catalog):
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
        awarded_total = sum(
            _number_or(result.get("awarded_score"), 0.0) for _, result in scored
        )
        score = _round2(awarded_total / max_total * 100) if max_total > 0 else 0.0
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


def _apply_scoring(state: _RunState) -> None:
    """按分类结果算总分 / 等级 / 维度分；无有效分类时整单 not_scored。

    ``exclude_not_applicable_v1`` 剔除整分类不适用并让剩余有效分类按权重归一化；缺省旧
    口径不剔除不归一化（权重除以 100 累加，不适用分类贡献 0）。
    """
    categories_by_id = {
        str(item.get("category_id") or ""): item for item in _frozen_categories(state)
    }
    exclude_na = (
        str(state.job.scoring_policy or "").strip() == SCORING_POLICY_EXCLUDE_NOT_APPLICABLE_V1
    )
    valid: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for result in state.category_results:
        if result.get("status") == RULE_RESULT_STATUS_NOT_APPLICABLE:
            continue
        score = result.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        category = categories_by_id.get(str(result.get("category_id") or ""), {})
        valid.append((category, result))
    if not valid:
        state.total_score = None
        state.dimension_scores = {}
        state.scoring_status = VOICE_QC_SCORING_NOT_SCORED
        state.result_status = VOICE_QC_RESULT_NOT_SCORED
        state.final_grade = FINAL_GRADE_NOT_SCORED
        return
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
    state.total_score = _round2(total)
    state.dimension_scores = dimension_scores
    state.scoring_status = VOICE_QC_SCORING_SCORED
    state.result_status = VOICE_QC_RESULT_SCORED
    state.final_grade = _final_grade(state.total_score)


def _primary_ticket(tickets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """取主子单：优先 is_primary=True，否则首条；无子单返回 None。"""
    if not tickets:
        return None
    for ticket in tickets:
        if ticket.get("is_primary") is True:
            return ticket
    return tickets[0]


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


def _summary_of(state: _RunState) -> dict[str, Any]:
    """拼 summary（无子单时省略 work_order_ticket 键，见 Q-27）。"""
    job = state.job
    interaction = job.interaction or {}
    tickets = job.tickets or []
    primary = _primary_ticket(tickets)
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
    summary["total_score"] = state.total_score
    summary["final_grade"] = state.final_grade
    return summary


async def _save_result(state: _RunState) -> None:
    """按 job_id 写或更新 qc_result（dict 写入以支持 not_scored 时 total_score=None）。"""
    job = state.job
    values: dict[str, Any] = {
        "result_id": job.result_id,
        "status": state.result_status,
        "scoring_status": state.scoring_status,
        "total_score": Decimal(str(state.total_score)) if state.total_score is not None else None,
        "final_grade": state.final_grade,
        "rule_results": state.rule_results,
        "category_results": state.category_results,
        "summary": state.summary,
        "related_tickets": [],
    }
    async with async_session_factory() as session, session.begin():
        crud = VoiceQcResultCRUD(session)
        existing = await crud.get(job_id=job.job_id)
        if existing is not None:
            await crud.update(id=existing.id, data=values)
        else:
            await crud.create(data={"job_id": job.job_id, **values})


def _report_payload(state: _RunState) -> dict[str, Any]:
    """装配 qc03 回调里的 Report 对象（v3 4.0 骨架；票 02 只求形状合法）。"""
    job = state.job
    interaction = dict(job.interaction or {})
    tickets = job.tickets or []
    primary = _primary_ticket(tickets)
    recording = job.recording or {}
    call_id = job.call_id
    if not call_id and recording.get("call_id") is not None:
        call_id = str(recording.get("call_id"))
    summary = state.summary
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
                "summary": "端到端穿线占位：未接入知识一致性检查",
            },
            "ticket_consistency": {
                "status": "consistent",
                "summary": "端到端穿线占位：未接入工单一致性检查",
            },
            "risks": [],
            "total_score": state.total_score,
            "ai_score": state.total_score,
            "final_grade": state.final_grade,
            "dimension_scores": dict(state.dimension_scores),
            "status": state.scoring_status,
        },
        "consistency_checks": [],
        "rule_release_id": state.release_id,
        "score_owner": "ai",
        "scoring_model": "category_rule",
        "rule_results": state.rule_results,
        "category_results": state.category_results,
    }


async def _save_report(job: VoiceQcJobSnapshot, payload: dict[str, Any]) -> str:
    """按 job_id 写或更新 qc_report，返回 report_id。"""
    report_id = f"report-{job.job_id}"
    async with async_session_factory() as session, session.begin():
        crud = VoiceQcReportCRUD(session)
        existing = await crud.get(job_id=job.job_id)
        if existing is not None:
            await crud.update(id=existing.id, data={"payload": payload})
        else:
            await crud.create(
                data=VoiceQcReportCreateSchema(
                    job_id=job.job_id,
                    report_id=report_id,
                    result_id=job.result_id,
                    interaction_id=job.interaction_id,
                    bus_team_id=job.bus_team_id,
                    payload=payload,
                )
            )
    return report_id


def _callback_identity(job: VoiceQcJobSnapshot) -> dict[str, Any]:
    """回调正文顶层的公共标识字段（v3 qc03 Callback 投影）。"""
    return {
        "job_id": job.job_id,
        "result_id": job.result_id,
        "batch_id": job.batch_id,
        "interaction_id": job.interaction_id,
    }


async def _open_ledger(job: VoiceQcJobSnapshot, body: dict[str, Any], *, kind: str) -> int:
    """回调前先落一行 running 台账，attempt 按 job 全局递增。

    Args:
        job: 任务快照（取 job_id / callback_url）。
        body: 本次实际发送的回调正文。
        kind: 回调类型（accepted/running/succeeded/failed/partial）。

    Returns:
        int: 新建台账行 ID，供回执回写。
    """
    async with async_session_factory() as session, session.begin():
        crud = VoiceQcCallbackLedgerCRUD(session)
        attempt = await crud.max_attempt(job_id=job.job_id) + 1
        row = await crud.create(
            data=VoiceQcCallbackLedgerCreateSchema(
                job_id=job.job_id,
                attempt=attempt,
                callback_kind=kind,
                target_url=job.callback_url,
                request_payload=body,
            )
        )
        return int(row.id)


async def _finish_ledger(
    ledger_id: int,
    *,
    status: str,
    response_code: int | None,
    response_body: dict[str, Any] | None = None,
    response_text: str | None = None,
    error_message: str | None = None,
) -> None:
    """回写回调台账的状态、响应投影与结束时间。"""
    async with async_session_factory() as session, session.begin():
        await VoiceQcCallbackLedgerCRUD(session).update(
            id=ledger_id,
            data={
                "status": status,
                "response_code": response_code,
                "response_body": response_body,
                "response_text": response_text,
                "error_message": error_message,
                "finished_time": datetime.now(UTC),
            },
        )


async def _finish_ledger_failure(
    ledger_id: int, error: gsi_contract.GsiContractError, *, status: str
) -> None:
    """回写一次失败的回调尝试（failed 或 exhausted）。"""
    await _finish_ledger(
        ledger_id,
        status=status,
        response_code=error.status_code,
        response_text=error.response_text or None,
        error_message=error.message,
    )


async def _send_callback_once(
    job: VoiceQcJobSnapshot, body: dict[str, Any], *, kind: str
) -> tuple[int, gsi_contract.GsiContractResponse | None, gsi_contract.GsiContractError | None]:
    """落一行台账并发送一次回调；成功即回写 succeeded，失败返回异常由调用方定去留。"""
    ledger_id = await _open_ledger(job, body, kind=kind)
    try:
        response = await gsi_contract.post_qc_callback(
            job.job_id, body, callback_url=job.callback_url
        )
    except gsi_contract.GsiContractError as exc:
        return ledger_id, None, exc
    await _finish_ledger(
        ledger_id,
        status=CALLBACK_STATUS_SUCCEEDED,
        response_code=response.status_code,
        response_body=response.body,
        response_text=None if response.body is not None else (response.text or None),
    )
    return ledger_id, response, None


async def _dispatch_progress_callback(job: VoiceQcJobSnapshot, *, status: str) -> None:
    """发送一次进度回调（accepted / running）：失败只记台账并告警，不阻塞流水线。"""
    body = {**_callback_identity(job), "status": status}
    ledger_id, _, error = await _send_callback_once(job, body, kind=status)
    if error is None:
        return
    await _finish_ledger_failure(ledger_id, error, status=CALLBACK_STATUS_FAILED)
    logger.warning(
        "qc 进度回调失败：job_id={} status={} code={} retryable={}",
        job.job_id,
        status,
        error.code,
        error.retryable,
    )


async def _dispatch_terminal_callback(
    job: VoiceQcJobSnapshot, body: dict[str, Any], *, kind: str
) -> tuple[str, int | None]:
    """发送终态回调并按 10/60/300 秒退避重试，返回（回调结果, 最后一次 HTTP 状态码）。

    body 由调用方构造一次，各次重试复用同一份对象：出站序列化确定性一致，仅签名头
    每次重新生成（新时间戳与新 nonce）。4xx 等不可重试错误立即停止记 ``failed``；
    可重试错误用尽重试预算后终行记 ``exhausted``。
    """
    delays = CALLBACK_RETRY_BACKOFF_SECONDS
    last_error: gsi_contract.GsiContractError | None = None
    for index in range(len(delays) + 1):
        ledger_id, response, error = await _send_callback_once(job, body, kind=kind)
        if error is None:
            return CALLBACK_STATUS_SUCCEEDED, response.status_code if response is not None else None
        last_error = error
        is_last_attempt = index >= len(delays)
        ledger_status = (
            CALLBACK_STATUS_EXHAUSTED
            if error.retryable and is_last_attempt
            else CALLBACK_STATUS_FAILED
        )
        await _finish_ledger_failure(ledger_id, error, status=ledger_status)
        if not error.retryable:
            logger.warning(
                "qc 终态回调不可重试失败：job_id={} kind={} code={} status={}",
                job.job_id,
                kind,
                error.code,
                error.status_code,
            )
            return ledger_status, error.status_code
        if is_last_attempt:
            logger.warning(
                "qc 终态回调重试穷尽：job_id={} kind={} code={} status={} attempts={}",
                job.job_id,
                kind,
                error.code,
                error.status_code,
                len(delays) + 1,
            )
            return ledger_status, error.status_code
        await wait_callback_backoff(delays[index])
    return CALLBACK_STATUS_EXHAUSTED, last_error.status_code if last_error is not None else None


async def _step_fetch_recording(state: _RunState, seq: int) -> None:
    """第一步：录音引用就位即视为拉取成功；无录音跳过但不中断任务。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_FETCH_RECORDING, seq) as outcome:
        recording = job.recording
        if not recording:
            outcome["status"] = STEP_SKIPPED
            outcome["error_message"] = "无可用录音（recording 为空），跳过录音拉取。"
            return
        outcome["output"] = {
            "call_id": recording.get("call_id") or job.call_id,
            "format": recording.get("format"),
            "duration_sec": recording.get("duration_sec"),
            "storage_type": recording.get("storage_type"),
        }


async def _step_asr(state: _RunState, seq: int) -> None:
    """第二步：已有转写文本则记录字数；无转写跳过（ASR 接入在后续票据）。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_ASR, seq) as outcome:
        transcript = (job.transcript or "").strip()
        if not transcript:
            outcome["status"] = STEP_SKIPPED
            outcome["error_message"] = "无可用转写文本（ASR 接入在后续票据），跳过转写。"
            return
        outcome["output"] = {"transcript_chars": len(transcript)}


async def _step_get_rule_catalog(state: _RunState, seq: int) -> None:
    """第三步：取规则目录；任务已有冻结快照时只读快照，不再外呼 qc04。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_GET_RULE_CATALOG, seq) as outcome:
        frozen_rules = _frozen_snapshot_rules(job.rule_set_snapshot)
        if frozen_rules is not None:
            state.rule_snapshot = dict(job.rule_set_snapshot or {})
            state.catalog = frozen_rules
            outcome["output"] = {
                "rule_count": len(state.catalog),
                "source": "frozen_snapshot",
            }
            return
        document = await fetch_rule_catalog()
        state.catalog_document = document
        outcome["output"] = {
            "generated_at": document.get("generated_at"),
            "source": "qc04",
            "team_count": len(document.get("teams") or []),
        }


async def _step_select_release(state: _RunState, seq: int) -> None:
    """第四步：按团队 + 关单时间选版（预选优先）并一次性冻结 rule_set_snapshot。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_SELECT_RELEASE, seq) as outcome:
        frozen = state.rule_snapshot
        if frozen is not None:
            release_id = str(frozen.get("release_id") or job.rule_release_id or "")
            if not release_id:
                raise _StepFailure("RULE_RELEASE_NOT_FOUND", "预选规则版本不存在")
            state.release_id = release_id
            outcome["output"] = {
                "category_count": len(frozen.get("categories") or []),
                "release_id": release_id,
                "rule_count": len(state.catalog),
                "source": "frozen_snapshot",
            }
            return
        if state.catalog_document is None:
            raise _StepFailure(DEFAULT_FAILURE_CODE, DEFAULT_FAILURE_MESSAGE)
        snapshot = build_rule_snapshot(job, state.catalog_document)
        release_id = str(snapshot.get("release_id") or "")
        updated = await JOB_SERVICE.update_fields(
            job.job_id,
            attempt=job.attempt,
            rule_release_id=release_id,
            rule_set_snapshot=snapshot,
        )
        if not updated:
            raise _StepFailure(DEFAULT_FAILURE_CODE, DEFAULT_FAILURE_MESSAGE)
        state.rule_snapshot = snapshot
        state.release_id = release_id
        state.catalog = [dict(rule) for rule in snapshot.get("rules") or []]
        outcome["output"] = {
            "category_count": len(snapshot.get("categories") or []),
            "release_id": release_id,
            "rule_count": len(state.catalog),
            "source": snapshot.get("source"),
        }


async def _step_judge_rules(state: _RunState, seq: int) -> None:
    """第五步：经 qc-rule-judge 场景取发布版模板，逐条规则输出三态判定。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_JUDGE_RULES, seq) as outcome:
        assets = await get_agent_runtime().scene(SCENE_QC_RULE_JUDGE)
        language = str((job.options or {}).get("language") or "zh-CN")
        rendered = assets.template.render({"language": language})
        logger.debug(
            "规则判定模板已渲染：job_id={} template={} chars={}",
            job.job_id,
            assets.label,
            len(rendered),
        )
        state.rule_results = await judge_rules(
            job,
            state.catalog,
            assets,
            rendered,
            rule_snapshot=state.rule_snapshot,
        )
        outcome["output"] = {"template": assets.label, "rule_results": state.rule_results}


async def _step_aggregate(state: _RunState, seq: int) -> None:
    """第六步：聚合逐规则结果、按计分口径算分类分与总分并写 qc_result。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    async with _track_step(state.job, STEP_AGGREGATE, seq) as outcome:
        state.category_results = _category_results(state)
        _apply_scoring(state)
        state.summary = _summary_of(state)
        await _save_result(state)
        outcome["output"] = {
            "total_score": state.total_score,
            "scoring_status": state.scoring_status,
            "final_grade": state.final_grade,
        }


async def _step_build_report(state: _RunState, seq: int) -> None:
    """第七步：装配 Report 对象并写 qc_report（最薄实现）。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_BUILD_REPORT, seq) as outcome:
        payload = _report_payload(state)
        report_id = await _save_report(job, payload)
        state.report_payload = payload
        outcome["output"] = {"report_id": report_id, "ticket_count": len(job.tickets or [])}


async def _step_dispatch_callback(state: _RunState, seq: int) -> None:
    """第八步：发 qc03 终态回调（失败按退避重试）；穷尽后任务仍按 succeeded 收尾。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_DISPATCH_CALLBACK, seq) as outcome:
        body = {
            **_callback_identity(job),
            "status": VOICE_QC_JOB_SUCCEEDED,
            "progress": 100,
            "result": state.report_payload,
        }
        callback_status, response_code = await _dispatch_terminal_callback(
            job, body, kind=CALLBACK_KIND_SUCCEEDED
        )
        outcome["output"] = {
            "callback_status": callback_status,
            "response_code": response_code,
        }


_STEP_HANDLERS: dict[str, Callable[[_RunState, int], Awaitable[None]]] = {
    STEP_FETCH_RECORDING: _step_fetch_recording,
    STEP_ASR: _step_asr,
    STEP_GET_RULE_CATALOG: _step_get_rule_catalog,
    STEP_SELECT_RELEASE: _step_select_release,
    STEP_JUDGE_RULES: _step_judge_rules,
    STEP_AGGREGATE: _step_aggregate,
    STEP_BUILD_REPORT: _step_build_report,
    STEP_DISPATCH_CALLBACK: _step_dispatch_callback,
}


async def _previous_round_rows(job_id: str, *, attempt: int) -> list[Any]:
    """读上一轮的步骤台账行（按 seq 升序）；无上一轮返回空列表。"""
    if attempt <= 0:
        return []
    async with async_session_factory() as session:
        return await VoiceQcStepCRUD(session).list_by_job_attempt(job_id, attempt=attempt)


async def _qc_result_exists(job_id: str) -> bool:
    """判断结果行是否已落库（续跑时确认 aggregate 的产物还在）。"""
    async with async_session_factory() as session:
        return await VoiceQcResultCRUD(session).get(job_id=job_id) is not None


async def _load_report_payload(job_id: str) -> dict[str, Any] | None:
    """读取已落库的报告 payload；不存在或为空返回 None。"""
    async with async_session_factory() as session:
        report = await VoiceQcReportCRUD(session).get(job_id=job_id)
    if report is None or not isinstance(report.payload, dict) or not report.payload:
        return None
    return dict(report.payload)


def _judge_output_results(row: Any) -> list[dict[str, Any]] | None:
    """取 judge_rules 台账 output 里的合集判定；合集式不拆行，缺则整步重判。"""
    if row is None or row.status != STEP_SUCCEEDED:
        return None
    output = row.output if isinstance(row.output, dict) else {}
    raw = output.get("rule_results")
    if not isinstance(raw, list):
        return None
    results = [dict(item) for item in raw if isinstance(item, dict)]
    return results or None


async def _plan_resume(
    job: VoiceQcJobSnapshot, state: _RunState, previous_rows: list[Any]
) -> int:
    """按上一轮台账决定续跑起点，并把起点之前步骤的产出恢复到本轮状态。

    起点取上一轮第一处未走完（缺失 / failed / running）的步骤，再按续跑边界回退：
    get_rule_catalog 的 output 只存投影、不含目录原文，缺冻结快照时重拉目录；
    judge_rules 合集式整步不拆行，缺 rule_results 时整步重判；aggregate 的结果行或
    build_report 的报告行缺失时对应步骤重做。前序产出从冻结快照、judge_rules 台账
    output 与已落库结果 / 报告确定性恢复。

    Args:
        job: 本轮任务快照（取冻结快照、release_id 与 job_id）。
        state: 本轮执行状态，按起点回填已恢复的前序产物。
        previous_rows: 上一轮（attempt-1）的步骤台账行。

    Returns:
        int: 本轮起始步骤下标（0 从头全量执行，len(VOICE_QC_STEPS) 表示只收尾）。
    """
    by_step = {row.step: row for row in previous_rows}
    done_statuses = (STEP_SUCCEEDED, STEP_SKIPPED)
    index = len(VOICE_QC_STEPS)
    for position, step in enumerate(VOICE_QC_STEPS):
        row = by_step.get(step)
        if row is None or row.status not in done_statuses:
            index = position
            break
    while index > 0:
        if index >= 3 and _frozen_snapshot_rules(job.rule_set_snapshot) is None:
            index = 2
            continue
        if index >= 5 and _judge_output_results(by_step.get(STEP_JUDGE_RULES)) is None:
            index = 4
            continue
        if index >= 6 and not await _qc_result_exists(job.job_id):
            index = 5
            continue
        if index >= 7 and await _load_report_payload(job.job_id) is None:
            index = 6
            continue
        break
    if index >= 3:
        snapshot = dict(job.rule_set_snapshot or {})
        state.rule_snapshot = snapshot
        state.catalog = _frozen_snapshot_rules(snapshot) or []
        state.release_id = str(job.rule_release_id or snapshot.get("release_id") or "") or None
    if index >= 5:
        state.rule_results = _judge_output_results(by_step.get(STEP_JUDGE_RULES)) or []
    if index >= 6:
        state.category_results = _category_results(state)
        _apply_scoring(state)
        state.summary = _summary_of(state)
    if index >= 7:
        payload = await _load_report_payload(job.job_id)
        state.report_payload = dict(payload) if payload is not None else {}
    return index


async def run_qc_job(job_id: str, attempt: int = 1) -> None:
    """驱动一条任务的八步流水线：顺序执行、每步留台账、失败即止并落任务终态。

    上一轮留有步骤台账时按断点续跑：从第一处未走完的步骤继续、不重复已完成步骤，
    也不再重发 accepted/running 进度回调；FATAL_STEPS 失败中断任务并落对应失败码，
    其余步骤失败跳过继续，由后续步骤按资料不全口径产出报告。

    Args:
        job_id: 质检任务业务主键。
        attempt: 期望的执行轮次（与行上 attempt 不符则直接放弃）。
    """
    job = await JOB_SERVICE.get_snapshot(job_id)
    if job is None or job.attempt != attempt:
        logger.warning("qc 流水线跳过：job_id={} 不存在或轮次不符（期望 {}）", job_id, attempt)
        return
    if not await JOB_SERVICE.mark_running(job_id, attempt=attempt):
        logger.warning("qc 流水线放弃：job_id={} attempt={} 已被接管", job_id, attempt)
        return
    state = _RunState(job=job)
    previous_rows = (
        await _previous_round_rows(job_id, attempt=attempt - 1) if attempt > 1 else []
    )
    is_resume = bool(previous_rows)
    current_step = VOICE_QC_STEPS[0]
    try:
        start_index = await _plan_resume(job, state, previous_rows) if is_resume else 0
        if not is_resume:
            await _dispatch_progress_callback(job, status=CALLBACK_KIND_ACCEPTED)
            await _dispatch_progress_callback(job, status=CALLBACK_KIND_RUNNING)
        for seq, step in enumerate(VOICE_QC_STEPS[start_index:], start=start_index + 1):
            current_step = step
            try:
                await _STEP_HANDLERS[step](state, seq)
            except Exception as exc:
                if step in FATAL_STEPS:
                    raise
                logger.warning(
                    "qc 非致命步骤失败，跳过继续：job_id={} attempt={} step={} error={}",
                    job_id,
                    attempt,
                    step,
                    exc,
                )
    except Exception as exc:
        error_code, error_message = _failure_of(exc, current_step)
        logger.exception(
            "qc 流水线失败：job_id={} attempt={} step={} code={}",
            job_id,
            attempt,
            current_step,
            error_code,
        )
        await JOB_SERVICE.fail(
            job_id, attempt=attempt, error_code=error_code, error_message=error_message
        )
        await _dispatch_terminal_callback(
            job,
            {
                **_callback_identity(job),
                "status": VOICE_QC_JOB_FAILED,
                "error_code": error_code,
                "error_message": error_message,
            },
            kind=CALLBACK_KIND_FAILED,
        )
        return
    await JOB_SERVICE.complete(job_id, attempt=attempt)


async def resume_unfinished_jobs() -> int:
    """启动清扫入口：抢占全部未终态任务并从台账断点续跑，返回本轮接管的任务数。

    attempt 乐观锁保证并发恢复同一任务时先到者得、后到者退避；进程内同时用
    in-flight 集合挡住本进程重叠的清扫触发，避免刚抢占的任务被下一次列表再次
    认领。options（含 test_only）原样保留，不因清扫改写。

    Returns:
        int: 本轮实际抢占并执行续跑的任务数。
    """
    snapshots = await JOB_SERVICE.list_unfinished()
    resumed = 0
    for snapshot in snapshots:
        if snapshot.job_id in _RESUMING_JOB_IDS:
            continue
        _RESUMING_JOB_IDS.add(snapshot.job_id)
        try:
            claimed = await JOB_SERVICE.claim_resume(
                snapshot.job_id, expected_attempt=snapshot.attempt
            )
            if not claimed:
                continue
            resumed += 1
            try:
                await run_qc_job(snapshot.job_id, attempt=snapshot.attempt + 1)
            except Exception:
                logger.exception(
                    "qc 续跑执行异常：job_id={} attempt={}",
                    snapshot.job_id,
                    snapshot.attempt + 1,
                )
        finally:
            _RESUMING_JOB_IDS.discard(snapshot.job_id)
    return resumed
