"""语音质检八步执行流水线（ADR-0014：手写 qc_step 台账 + 顺序驱动，不引入 StateGraph）。

三条硬边界：

1. 每步进入时在 ``sbp_ai_voice_qc_step`` 建一行 ``running``，退出时带 ``attempt`` 乐观锁回写终态；
2. 规则判定走 ``qc-rule-judge`` 场景注入缝（S3）取模板发布版，规则目录与选版冻结见 ``rule_catalog.py``；
3. 出站回调只经 ``core/clients/gsi_contract.py``（ADR-0013），本模块负责落 ``qc_callback_ledger``。
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.core.agents import SCENE_QC_RULE_JUDGE, get_agent_runtime
from app.core.clients import gsi_contract
from app.core.database import async_session_factory
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.modules.voice.qc_callback_ledger.crud import VoiceQcCallbackLedgerCRUD
from app.modules.voice.qc_callback_ledger.model import (
    CALLBACK_KIND_SUCCEEDED,
    CALLBACK_STATUS_FAILED,
    CALLBACK_STATUS_SUCCEEDED,
)
from app.modules.voice.qc_callback_ledger.schema import VoiceQcCallbackLedgerCreateSchema
from app.modules.voice.qc_job.model import VOICE_QC_JOB_SUCCEEDED
from app.modules.voice.qc_job.rule_catalog import (
    RuleCatalogError,
    build_rule_snapshot,
    fetch_rule_catalog,
)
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

DEFAULT_FAILURE_CODE = "INTERNAL_ERROR"
DEFAULT_FAILURE_MESSAGE = "服务内部错误，请稍后重试"
#: 每步失败时的兜底任务级失败码（v3 码表）
STEP_DEFAULT_FAILURES: dict[str, tuple[str, str]] = {
    STEP_GET_RULE_CATALOG: ("RULE_CATALOG_UNAVAILABLE", "规则目录暂不可用，请稍后重试"),
    STEP_SELECT_RELEASE: ("RULE_RELEASE_NOT_FOUND", "预选规则版本不存在"),
    STEP_JUDGE_RULES: ("LLM_FAILED", "规则执行失败：模型服务不可用"),
}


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


def _placeholder_rule_results(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按规则目录生成占位判定结果（三态枚举合法；票 02 只穿线不接模型）。"""
    results: list[dict[str, Any]] = []
    for rule in catalog:
        max_score = float(rule.get("max_score") or 100.0)
        raw_score = 100.0
        awarded_score = round(raw_score * max_score / 100, 2)
        results.append(
            {
                "rule_id": str(rule.get("rule_id") or ""),
                "version_no": str(rule.get("version_no") or "V1.0"),
                "category_id": str(rule.get("category_id") or ""),
                "raw_score": raw_score,
                "awarded_score": awarded_score,
                "deduction": round(max_score - awarded_score, 2),
                "passed": True,
                "reason": "端到端穿线占位判定",
                "evidence": [],
                "status": RULE_RESULT_STATUS_SCORED,
            }
        )
    return results


def _final_grade(score: float) -> str:
    """总分转等级：优秀 ≥ 90、一般 70–90、较差 < 70。"""
    if score >= GRADE_EXCELLENT_THRESHOLD:
        return FINAL_GRADE_EXCELLENT
    if score >= GRADE_AVERAGE_THRESHOLD:
        return FINAL_GRADE_AVERAGE
    return FINAL_GRADE_POOR


def _category_results(
    catalog: list[dict[str, Any]], rule_results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """按 category_id 聚合分类分（Σ awarded ÷ Σ max × 100，不含 not_applicable）。"""
    max_by_rule = {str(rule.get("rule_id")): float(rule.get("max_score") or 0.0) for rule in catalog}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for result in rule_results:
        category_id = str(result.get("category_id") or "uncategorized")
        grouped.setdefault(category_id, []).append(result)
    category_results: list[dict[str, Any]] = []
    for category_id, items in grouped.items():
        statuses = {item.get("status") for item in items}
        if RULE_RESULT_STATUS_SCORED in statuses:
            status = RULE_RESULT_STATUS_SCORED
        elif RULE_RESULT_STATUS_MISSING in statuses:
            status = RULE_RESULT_STATUS_MISSING
        else:
            status = RULE_RESULT_STATUS_NOT_APPLICABLE
        if status == RULE_RESULT_STATUS_NOT_APPLICABLE:
            category_results.append(
                {
                    "category_id": category_id,
                    "score": None,
                    "passed": None,
                    "reason": "本分类所有规则不适用",
                    "status": status,
                }
            )
            continue
        scorable = [
            item
            for item in items
            if item.get("status") in (RULE_RESULT_STATUS_SCORED, RULE_RESULT_STATUS_MISSING)
        ]
        max_total = sum(max_by_rule.get(str(item.get("rule_id")), 0.0) for item in scorable)
        awarded_total = sum(
            float(item.get("awarded_score") or 0.0)
            for item in scorable
            if item.get("status") == RULE_RESULT_STATUS_SCORED
        )
        score = round(awarded_total / max_total * 100, 2) if max_total > 0 else 0.0
        category_results.append(
            {
                "category_id": category_id,
                "score": score,
                "passed": score >= GRADE_AVERAGE_THRESHOLD,
                "reason": "端到端穿线占位聚合",
                "status": status,
            }
        )
    return category_results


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
            "dimension_scores": {},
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


async def _open_ledger(job: VoiceQcJobSnapshot, body: dict[str, Any]) -> int:
    """回调前先落一行 running 台账，返回行 ID 供回执回写。"""
    async with async_session_factory() as session, session.begin():
        row = await VoiceQcCallbackLedgerCRUD(session).create(
            data=VoiceQcCallbackLedgerCreateSchema(
                job_id=job.job_id,
                attempt=job.attempt,
                callback_kind=CALLBACK_KIND_SUCCEEDED,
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
    """第五步：经 qc-rule-judge 场景注入缝渲染骨架，返回占位假回执（三态枚举合法）。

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
            "规则判定场景骨架已渲染：job_id={} template={} chars={}",
            job.job_id,
            assets.label,
            len(rendered),
        )
        state.rule_results = _placeholder_rule_results(state.catalog)
        outcome["output"] = {"template": assets.label, "rule_results": state.rule_results}


async def _step_aggregate(state: _RunState, seq: int) -> None:
    """第六步：聚合逐规则结果、算总分 / 等级 / 分类分并写 qc_result。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    async with _track_step(state.job, STEP_AGGREGATE, seq) as outcome:
        scored = [r for r in state.rule_results if r.get("status") == RULE_RESULT_STATUS_SCORED]
        if scored:
            total = round(sum(float(r.get("awarded_score") or 0.0) for r in scored), 2)
            state.total_score = total
            state.scoring_status = VOICE_QC_SCORING_SCORED
            state.result_status = VOICE_QC_RESULT_SCORED
            state.final_grade = _final_grade(total)
        else:
            state.total_score = None
            state.scoring_status = VOICE_QC_SCORING_NOT_SCORED
            state.result_status = VOICE_QC_RESULT_NOT_SCORED
            state.final_grade = FINAL_GRADE_NOT_SCORED
        state.category_results = _category_results(state.catalog, state.rule_results)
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
    """第八步：调 gsi_contract.post_qc_callback 发 qc03 回调并落 qc_callback_ledger。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_DISPATCH_CALLBACK, seq) as outcome:
        body = {
            "job_id": job.job_id,
            "result_id": job.result_id,
            "batch_id": job.batch_id,
            "interaction_id": job.interaction_id,
            "status": VOICE_QC_JOB_SUCCEEDED,
            "progress": 100,
            "result": state.report_payload,
        }
        ledger_id = await _open_ledger(job, body)
        try:
            response = await gsi_contract.post_qc_callback(
                job.job_id, body, callback_url=job.callback_url
            )
        except gsi_contract.GsiContractError as exc:
            await _finish_ledger(
                ledger_id,
                status=CALLBACK_STATUS_FAILED,
                response_code=exc.status_code,
                response_text=exc.response_text or None,
                error_message=exc.message,
            )
            raise
        await _finish_ledger(
            ledger_id,
            status=CALLBACK_STATUS_SUCCEEDED,
            response_code=response.status_code,
            response_body=response.body,
            response_text=None if response.body is not None else (response.text or None),
        )
        outcome["output"] = {
            "callback_status": CALLBACK_STATUS_SUCCEEDED,
            "response_code": response.status_code,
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


async def run_qc_job(job_id: str, attempt: int = 1) -> None:
    """驱动一条任务的八步流水线：顺序执行、每步留台账、失败即止并落任务终态。

    Args:
        job_id: 质检任务 ID。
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
    current_step = VOICE_QC_STEPS[0]
    try:
        for seq, step in enumerate(VOICE_QC_STEPS, start=1):
            current_step = step
            await _STEP_HANDLERS[step](state, seq)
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
        return
    await JOB_SERVICE.complete(job_id, attempt=attempt)
