"""语音质检八步执行流水线（ADR-0014：手写 qc_step 台账 + 顺序驱动，不引入 StateGraph）。

三条硬边界：

1. 每步进入时在 ``sbp_ai_voice_qc_step`` 建一行 ``running``，退出时带 ``attempt`` 乐观锁回写终态；
   步骤生命周期顺序复用 ``core.step_ledger``，这里只保留 voice 域 adapter、失败码映射与续跑边界；
2. 规则判定走 ``qc-rule-judge`` 场景注入缝（S3）取模板发布版，规则目录与选版冻结见 ``rule_catalog.py``；
3. 出站回调只经 ``core/clients/gsi_contract.py``（ADR-0013），本模块负责落 ``qc_callback_ledger``。
"""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.core.agents import SCENE_QC_REPORT_SUMMARY, SCENE_QC_RULE_JUDGE, get_agent_runtime
from app.core.clients import gsi_contract
from app.core.database import async_session_factory
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.step_ledger import (
    StepOutcome,
    first_unfinished_index,
    step_run,
)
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
from app.modules.voice.qc_job.recording import (
    DownloadedRecording,
    RecordingError,
    download_recording,
    transcribe_recording,
)
from app.modules.voice.qc_job.report_summary import (
    deterministic_report_summary,
    generate_report_summary,
)
from app.modules.voice.qc_job.rule_catalog import (
    RuleCatalogError,
    build_rule_snapshot,
    fetch_rule_catalog,
)
from app.modules.voice.qc_job.rule_judge import RuleJudgeError, judge_rules
from app.modules.voice.qc_job.rule_scoring import (
    Assessment,
    ReportSummaryContent,
    apply_report_summary,
    assemble,
)
from app.modules.voice.qc_job.service import VoiceQcJobService, VoiceQcJobSnapshot
from app.modules.voice.qc_report.crud import VoiceQcReportCRUD
from app.modules.voice.qc_report.schema import VoiceQcReportCreateSchema
from app.modules.voice.qc_result.crud import VoiceQcResultCRUD
from app.modules.voice.qc_step.schema import VoiceQcStepCreateSchema
from app.modules.voice.qc_step.crud import VoiceQcStepCRUD
from app.modules.voice.qc_step.model import (
    FATAL_STEPS,
    STEP_AGGREGATE,
    STEP_ASR,
    STEP_BUILD_REPORT,
    STEP_DISPATCH_CALLBACK,
    STEP_FETCH_RECORDING,
    STEP_GET_RULE_CATALOG,
    STEP_JUDGE_RULES,
    STEP_SELECT_RELEASE,
    STEP_SUCCEEDED,
    VOICE_QC_STEPS,
)

JOB_SERVICE = VoiceQcJobService()

#: 本进程正在续跑的任务 ID（挡住本进程并发/重叠的启动清扫重复认领）
_RESUMING_JOB_IDS: set[str] = set()

DEFAULT_FAILURE_CODE = "INTERNAL_ERROR"
DEFAULT_FAILURE_MESSAGE = "服务内部错误，请稍后重试"
#: 每步失败时的兜底任务级失败码（v3 码表）
STEP_DEFAULT_FAILURES: dict[str, tuple[str, str]] = {
    STEP_FETCH_RECORDING: ("AUDIO_DOWNLOAD_FAILED", "录音下载失败：来源服务暂时不可用"),
    STEP_ASR: ("ASR_FAILED", "录音转写失败：转写服务不可用"),
    STEP_GET_RULE_CATALOG: ("RULE_CATALOG_UNAVAILABLE", "规则目录暂不可用，请稍后重试"),
    STEP_SELECT_RELEASE: ("RULE_RELEASE_NOT_FOUND", "预选规则版本不存在"),
    STEP_JUDGE_RULES: ("LLM_FAILED", "规则执行失败：模型服务不可用"),
}

#: 终态回调重试口径：初始 1 次 + 最多重试 3 次（10/60/300 秒）
CALLBACK_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (10, 60, 300)

#: 台账错误摘要里裸 URL 的脱敏模式（不回显录音地址等敏感链接）
_URL_PATTERN = re.compile(r"https?://\S+")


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
    assessment: Assessment | None = None
    recording: DownloadedRecording | None = None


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
    if isinstance(exc, RecordingError):
        return exc.code, exc.message
    if isinstance(exc, CustomException):
        logger.warning(
            "语音质检业务异常：step={} status_code={} detail={}",
            step,
            exc.status_code,
            exc.msg,
        )
        return default_code, default_message
    if isinstance(exc, gsi_contract.GsiContractError):
        logger.warning("语音质检出站契约异常：step={} detail={}", step, exc)
        return default_code, default_message
    detail = str(exc).strip()
    logger.warning(
        "语音质检步骤异常：step={} type={} detail={}",
        step,
        type(exc).__name__,
        detail or "-",
    )
    return default_code, default_message


class _VoiceStepAdapter:
    """语音侧步骤台账适配器：自开短事务建行，退出时按 ``attempt`` 乐观锁回写。"""

    async def begin(
        self, *, job_id: str, attempt: int, step: str, seq: int | None = None
    ) -> tuple[str, int, str]:
        """登记一步开始（running），返回按 ``(job_id, attempt, step)`` 定位的句柄。

        Args:
            job_id: 关联 qc_job.job_id。
            attempt: 当前执行轮次。
            step: 八步枚举之一。
            seq: 步骤序号（语音台账必填）。
        """
        async with async_session_factory() as session, session.begin():
            await VoiceQcStepCRUD(session).create(
                VoiceQcStepCreateSchema(
                    job_id=job_id, attempt=attempt, step=step, seq=seq
                )
            )
        return job_id, attempt, step

    async def finish(self, handle: tuple[str, int, str], outcome: StepOutcome) -> None:
        """带 attempt 乐观锁回写一步终态；未命中（被新轮次接管）只告警。

        Args:
            handle: :meth:`begin` 返回的 ``(job_id, attempt, step)``。
            outcome: 本步终态、续跑快照与失败原因。
        """
        job_id, attempt, step = handle
        async with async_session_factory() as session, session.begin():
            updated = await VoiceQcStepCRUD(session).finish_if_attempt(
                job_id=job_id,
                attempt=attempt,
                step=step,
                values={
                    "status": outcome.status,
                    "output": outcome.output,
                    "error_code": outcome.error_code,
                    "error_message": outcome.error_message,
                    "finished_time": datetime.now(UTC),
                },
            )
        if not updated:
            logger.warning(
                "qc_step 乐观锁回写未命中：job_id={} attempt={} step={}",
                job_id,
                attempt,
                step,
            )


_STEP_ADAPTER = _VoiceStepAdapter()


@asynccontextmanager
async def _track_step(job: VoiceQcJobSnapshot, step: str, seq: int) -> AsyncIterator[StepOutcome]:
    """跑一步并落台账：把任务键与失败码映射接到共享步骤生命周期。

    Args:
        job: 任务快照（取 job_id 与 attempt）。
        step: 八步枚举之一。
        seq: 步骤序号。

    Returns:
        AsyncIterator[StepOutcome]: 可写的步骤产出句柄（status / output / error_code / error_message）。
    """
    async with step_run(
        _STEP_ADAPTER,
        job_id=job.job_id,
        attempt=job.attempt,
        step=step,
        seq=seq,
        error_mapper=lambda exc: _failure_of(exc, step),
    ) as outcome:
        yield outcome


def _frozen_snapshot_rules(snapshot: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """取冻结快照里的平铺规则；快照缺失或规则为空返回 None（需要重新拉取目录）。"""
    if not isinstance(snapshot, dict):
        return None
    rules = snapshot.get("rules")
    if not isinstance(rules, list):
        return None
    frozen = [dict(rule) for rule in rules if isinstance(rule, dict)]
    return frozen or None


async def _save_result(state: _RunState, assessment: Assessment) -> None:
    """按 job_id 写或更新 qc_result（dict 写入以支持 not_scored 时 total_score=None）。

    Args:
        state: 本轮执行状态，取任务快照与逐规则判定。
        assessment: 本轮评定产物，提供计分与分类结果字段。
    """
    job = state.job
    total_score = assessment.total_score
    values: dict[str, Any] = {
        "result_id": job.result_id,
        "status": assessment.result_status,
        "scoring_status": assessment.scoring_status,
        "total_score": Decimal(str(total_score)) if total_score is not None else None,
        "final_grade": assessment.final_grade,
        "rule_results": state.rule_results,
        "category_results": assessment.category_results,
        "summary": assessment.summary,
        "related_tickets": [],
    }
    async with async_session_factory() as session, session.begin():
        crud = VoiceQcResultCRUD(session)
        existing = await crud.get(job_id=job.job_id)
        if existing is not None:
            await crud.update(id=existing.id, data=values)
        else:
            await crud.create(data={"job_id": job.job_id, **values})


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


def _ledger_error_message(error: gsi_contract.GsiContractError) -> str:
    """把出站失败归一为台账可读摘要：业务码 / HTTP 状态与文案摘要，URL 一律脱敏。

    Args:
        error: 出站契约失败异常。

    Returns:
        str: 写入台账 ``error_message`` 的摘要文本。
    """
    parts: list[str] = []
    if error.business_code is not None:
        parts.append(f"业务码 {error.business_code}")
    if error.status_code is not None:
        parts.append(f"HTTP {error.status_code}")
    if not parts:
        return " ".join(_URL_PATTERN.sub("[URL]", error.message.strip()).split())[:300]
    summary = _URL_PATTERN.sub("[URL]", (error.summary or error.response_text or "").strip())
    summary = " ".join(summary.split())[:200]
    prefix = " / ".join(parts)
    return f"{prefix}：{summary}" if summary else prefix


async def _finish_ledger_failure(
    ledger_id: int, error: gsi_contract.GsiContractError, *, status: str
) -> None:
    """回写一次失败的回调尝试（failed 或 exhausted）。

    Args:
        ledger_id: 台账行 ID。
        error: 出站契约失败异常。
        status: 终态（failed / exhausted）。
    """
    await _finish_ledger(
        ledger_id,
        status=status,
        response_code=error.status_code,
        response_body=error.response_body,
        response_text=error.response_text or None,
        error_message=_ledger_error_message(error),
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
    """发送终态回调（初始 1 次 + 最多重试 3 次，10/60/300 秒），返回（回调结果, 最后一次 HTTP 状态码）。

    body 由调用方构造一次，各次重试复用同一份对象：出站序列化确定性一致，仅签名头
    每次重新生成（新时间戳与新 nonce）。4xx 等不可重试错误立即停止记 ``failed``；
    可重试错误用尽重试预算后终行记 ``exhausted``。

    Args:
        job: 本轮任务快照。
        body: 终态回调正文。
        kind: 回调类型（succeeded / failed）。

    Returns:
        tuple[str, int | None]: 回调终态与最后一次 HTTP 状态码。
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
    """第一步：把任务录音流式下载到本地临时文件；无录音或已有转写文本时跳过。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_FETCH_RECORDING, seq) as outcome:
        recording = job.recording
        if not recording:
            outcome.skip("无可用录音（recording 为空），跳过录音拉取。")
            return
        if (job.transcript or "").strip():
            outcome.skip("已有转写文本，跳过录音拉取。")
            return
        downloaded = await download_recording(recording)
        state.recording = downloaded
        outcome.record(
            output={
                "call_id": recording.get("call_id") or job.call_id,
                "format": downloaded.format,
                "duration_sec": recording.get("duration_sec"),
                "size_bytes": downloaded.size_bytes,
                "storage_type": recording.get("storage_type"),
            }
        )


async def _step_asr(state: _RunState, seq: int) -> None:
    """第二步：没有转写文本时用默认 ASR 客户端转写已下载录音并写入任务行；结束后删临时文件。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_ASR, seq) as outcome:
        transcript = (job.transcript or "").strip()
        if transcript:
            _cleanup_recording(state)
            outcome.record(output={"transcript_chars": len(transcript)})
            return
        downloaded = state.recording
        if downloaded is None:
            outcome.skip("无可用录音与转写文本，跳过转写。")
            return
        try:
            text = await transcribe_recording(downloaded)
            updated = await JOB_SERVICE.update_fields(job.job_id, attempt=job.attempt, transcript=text)
            if not updated:
                raise _StepFailure(DEFAULT_FAILURE_CODE, DEFAULT_FAILURE_MESSAGE)
            state.job = replace(job, transcript=text)
        finally:
            _cleanup_recording(state)
        outcome.record(output={"transcript_chars": len(text), "source": "asr"})


def _cleanup_recording(state: _RunState) -> None:
    """删除本轮落盘的录音临时文件并清空状态引用；删除失败只告警。"""
    downloaded = state.recording
    if downloaded is None:
        return
    state.recording = None
    try:
        downloaded.path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("清理质检录音临时文件失败：path={} error={}", downloaded.path, exc)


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
            outcome.record(
                output={
                    "rule_count": len(state.catalog),
                    "source": "frozen_snapshot",
                }
            )
            return
        # Q-05：单个 job_id 首次执行（尚无冻结快照）不复用受理前已存在的旧快照；
        # 同批后执行任务可共享本批新拉取，避免对 GSI 造成目录风暴
        document = await fetch_rule_catalog(min_fetched_at=job.created_time)
        state.catalog_document = document
        outcome.record(
            output={
                "generated_at": document.get("generated_at"),
                "source": "qc04",
                "team_count": len(document.get("teams") or []),
            }
        )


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
            outcome.record(
                output={
                    "category_count": len(frozen.get("categories") or []),
                    "release_id": release_id,
                    "rule_count": len(state.catalog),
                    "source": "frozen_snapshot",
                }
            )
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
        outcome.record(
            output={
                "category_count": len(snapshot.get("categories") or []),
                "release_id": release_id,
                "rule_count": len(state.catalog),
                "source": snapshot.get("source"),
            }
        )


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
        outcome.record(output={"template": assets.label, "rule_results": state.rule_results})


async def _step_aggregate(state: _RunState, seq: int) -> None:
    """第六步：聚合逐规则结果、按计分口径算分类分与总分并写 qc_result。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    async with _track_step(state.job, STEP_AGGREGATE, seq) as outcome:
        assessment = assemble(
            state.job,
            state.rule_results,
            catalog=state.catalog,
            rule_snapshot=state.rule_snapshot,
            release_id=state.release_id,
        )
        state.assessment = assessment
        await _save_result(state, assessment)
        outcome.record(
            output={
                "total_score": assessment.total_score,
                "scoring_status": assessment.scoring_status,
                "final_grade": assessment.final_grade,
            }
        )


async def _report_summary_content(
    job: VoiceQcJobSnapshot,
    assessment: Assessment,
    catalog: list[dict[str, Any]],
) -> ReportSummaryContent:
    """取 qc-report-summary 场景并生成摘要内容；场景或模板不可用时降级确定性模板。

    Args:
        job: 任务快照。
        assessment: 当前评定产物。
        catalog: 规则目录（取规则名生成降级建议）。

    Returns:
        ReportSummaryContent: 模型生成或确定性降级的摘要内容。
    """
    try:
        assets = await get_agent_runtime().scene(SCENE_QC_REPORT_SUMMARY)
        language = str((job.options or {}).get("language") or "zh-CN")
        rendered = assets.template.render({"language": language})
        logger.debug(
            "报告摘要模板已渲染：job_id={} template={} chars={}",
            job.job_id,
            assets.label,
            len(rendered),
        )
        return await generate_report_summary(
            job, assessment, assets, rendered, catalog=catalog
        )
    except Exception as exc:  # noqa: BLE001 场景不可用/渲染失败降级，不阻断任务成功与回调
        logger.warning(
            "报告摘要场景不可用，降级确定性模板：job_id={} error={}", job.job_id, exc
        )
        return deterministic_report_summary(job, assessment, catalog=catalog)


async def _step_build_report(state: _RunState, seq: int) -> None:
    """第七步：生成报告摘要并装配 Report 对象写 qc_report（摘要失败降级确定性模板）。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_BUILD_REPORT, seq) as outcome:
        assessment = state.assessment
        if assessment is None:
            assessment = assemble(
                job,
                state.rule_results,
                catalog=state.catalog,
                rule_snapshot=state.rule_snapshot,
                release_id=state.release_id,
            )
        content = await _report_summary_content(job, assessment, state.catalog)
        assessment = apply_report_summary(assessment, content)
        state.assessment = assessment
        await _save_result(state, assessment)
        report_id = await _save_report(job, assessment.report)
        outcome.record(output={"report_id": report_id, "ticket_count": len(job.tickets or [])})


async def _step_dispatch_callback(state: _RunState, seq: int) -> None:
    """第八步：发 qc03 终态回调（失败按退避重试）；穷尽后任务仍按 succeeded 收尾。

    Args:
        state: 本轮执行状态。
        seq: 步骤序号。
    """
    job = state.job
    async with _track_step(job, STEP_DISPATCH_CALLBACK, seq) as outcome:
        assessment = state.assessment
        body = {
            **_callback_identity(job),
            "status": VOICE_QC_JOB_SUCCEEDED,
            "progress": 100,
            "result": assessment.report if assessment is not None else {},
        }
        callback_status, response_code = await _dispatch_terminal_callback(
            job, body, kind=CALLBACK_KIND_SUCCEEDED
        )
        outcome.record(
            output={
                "callback_status": callback_status,
                "response_code": response_code,
            }
        )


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
    index = first_unfinished_index(
        VOICE_QC_STEPS, {row.step: row.status for row in previous_rows}
    )
    while index > 0:
        if index >= 1 and job.recording and not (job.transcript or "").strip():
            # 录音临时文件不跨轮次保留：只要有录音且尚无转写文本，就必须从拉取重做
            index = 0
            continue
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
        state.assessment = assemble(
            job,
            state.rule_results,
            catalog=state.catalog,
            rule_snapshot=state.rule_snapshot,
            release_id=state.release_id,
        )
    if index >= 7:
        payload = await _load_report_payload(job.job_id)
        if payload is not None and state.assessment is not None:
            state.assessment = replace(state.assessment, report=dict(payload))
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
    finally:
        _cleanup_recording(state)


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
