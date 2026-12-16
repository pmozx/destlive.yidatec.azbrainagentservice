"""qc01 批量受理、qc02 状态查询与 qc06 单规则试跑编排：试跑复用同一判定实现但不落 voice 表。"""

from dataclasses import replace
from typing import Any

from pydantic import JsonValue

from app.core.agents import SCENE_QC_RULE_JUDGE, get_agent_runtime
from app.core.database import async_session_factory
from app.core.logger import logger
from app.modules.voice.qc_callback_ledger.crud import VoiceQcCallbackLedgerCRUD
from app.modules.voice.qc_callback_ledger.model import CALLBACK_KIND_SUCCEEDED
from app.modules.voice.qc_job.model import (
    VOICE_QC_JOB_FAILED,
    VOICE_QC_JOB_QUEUED,
    VOICE_QC_JOB_SUCCEEDED,
)
from app.modules.voice.qc_job.recording import (
    AUDIO_DOWNLOAD_FAILED,
    RecordingError,
    download_and_transcribe,
)
from app.modules.voice.qc_job.rule_judge import (
    RULE_JUDGE_FAILED_MESSAGE,
    RuleJudgeError,
    judge_rules,
)
from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema
from app.modules.voice.qc_job.service import VoiceQcJobService, VoiceQcJobSnapshot
from app.modules.voice.qc_report.crud import VoiceQcReportCRUD

from ...base.deps import idempotency_payload
from ...base.idempotency import SCOPE_JOB, lookup_result
from .schema import (
    QcBatchReceipt,
    QcBatchReceiptData,
    QcBatchRequest,
    QcEvidence,
    QcJobRef,
    QcJobRejection,
    QcJobStatusData,
    QcRuleTestRequest,
    QcRuleTestResult,
)

#: 多子单的处理人 / 业务团队 / release_id 不一致（固定文案：码值：中文说明）
REJECT_TICKET_DATA_INCONSISTENT = (
    "TICKET_DATA_INCONSISTENT：多子单的处理人、业务团队或 release_id 不一致，无法合并质检"
)
#: 无子单且 interaction.close_time 缺失，无法选版
REJECT_INTERACTION_CLOSE_TIME_MISSING = (
    "INTERACTION_CLOSE_TIME_MISSING：无子单且 interaction.close_time 缺失，无法选版"
)
#: 已知的 matched_by 枚举；出现未知值只告警不拒收（向前兼容）
KNOWN_MATCHED_BY = frozenset({"assigned_id_to_username", "interaction_close_time"})
#: 幂等摘要剔除的录音字段：GSI 重签会刷新录音地址，不应判成换正文（Q-03 二轮）
_QC_VOLATILE_RECORDING_FIELDS = ("url", "oss_url")

JOB_SERVICE = VoiceQcJobService()

#: 06 试跑里唯一视为可读的录音态；其余状态沿用既有口径，不下载、不转写
_RULE_TEST_READY_RECORDING_STATUS = "ready"


def qc_idempotency_payload(payload: JsonValue) -> JsonValue:
    """qc01 幂等摘要正文：沿用基座剔除授权时钟，再去掉每条任务的录音地址字段。

    Args:
        payload: 已解析的请求正文。

    Returns:
        JsonValue: 剔除时效与录音地址后的新对象；非对象正文原样返回。
    """
    normalized = idempotency_payload(payload)
    if not isinstance(normalized, dict):
        return normalized
    jobs = normalized.get("jobs")
    if not isinstance(jobs, list):
        return normalized
    cleaned_jobs: list[JsonValue] = []
    for job in jobs:
        if not isinstance(job, dict):
            cleaned_jobs.append(job)
            continue
        job_copy = dict(job)
        task_input = job_copy.get("input")
        if isinstance(task_input, dict):
            input_copy = dict(task_input)
            recording = input_copy.get("recording")
            if isinstance(recording, dict):
                input_copy["recording"] = {
                    key: value
                    for key, value in recording.items()
                    if key not in _QC_VOLATILE_RECORDING_FIELDS
                }
            job_copy["input"] = input_copy
        cleaned_jobs.append(job_copy)
    out = dict(normalized)
    out["jobs"] = cleaned_jobs
    return out


def qc_rule_test_idempotency_payload(payload: JsonValue) -> JsonValue:
    """qc06 幂等摘要正文：沿用基座剔除授权时钟，再去掉 input.recordings[] 的录音地址字段。

    Args:
        payload: 已解析的请求正文。

    Returns:
        JsonValue: 剔除时效与录音地址后的新对象；非对象正文原样返回。
    """
    normalized = idempotency_payload(payload)
    if not isinstance(normalized, dict):
        return normalized
    test_input = normalized.get("input")
    if not isinstance(test_input, dict):
        return normalized
    recordings = test_input.get("recordings")
    if not isinstance(recordings, list):
        return normalized
    cleaned_recordings: list[JsonValue] = []
    for recording in recordings:
        if not isinstance(recording, dict):
            cleaned_recordings.append(recording)
            continue
        cleaned_recordings.append(
            {
                key: value
                for key, value in recording.items()
                if key not in _QC_VOLATILE_RECORDING_FIELDS
            }
        )
    input_copy = dict(test_input)
    input_copy["recordings"] = cleaned_recordings
    out = dict(normalized)
    out["input"] = input_copy
    return out


def _warn_unknown_matched_by(job: QcJobRef) -> None:
    """matched_by 出现未知枚举时只告警不拒收。"""
    for context in job.input.assignment_context:
        matched_by = context.get("matched_by")
        if matched_by is not None and matched_by not in KNOWN_MATCHED_BY:
            logger.warning(
                "qc01 受理遇到未知 matched_by：job_id={} matched_by={}",
                job.job_id,
                matched_by,
            )


def _reject_reason(job: QcJobRef) -> str | None:
    """按 v3 受理口径判断是否拒收；通过返回 None，否则返回固定拒收文案。

    Args:
        job: 批次中的一条任务引用。

    Returns:
        str | None: 拒收原因（「码值：中文说明」）或 None。
    """
    _warn_unknown_matched_by(job)
    tickets = job.input.tickets
    if tickets:
        assigned_ids = {ticket.get("assigned_id") for ticket in tickets}
        team_ids = {ticket.get("bus_team_id") for ticket in tickets}
        release_ids = {context.get("release_id") for context in job.input.assignment_context}
        if len(assigned_ids) > 1 or len(team_ids) > 1 or len(release_ids) > 1:
            return REJECT_TICKET_DATA_INCONSISTENT
        return None
    close_time = job.input.interaction.get("close_time")
    if close_time is None or not str(close_time).strip():
        return REJECT_INTERACTION_CLOSE_TIME_MISSING
    return None


async def accept_qc_batch(payload: QcBatchRequest) -> tuple[QcBatchReceipt, list[str]]:
    """逐条受理 qc01 任务：返回回执与需在后台拉起流水线的 job_id 列表。

    Args:
        payload: 已通过 Pydantic 校验的批量提交请求。

    Returns:
        tuple[QcBatchReceipt, list[str]]: 契约回执 + 待执行 job_id（新建或仍为 queued）。
    """
    accepted = 0
    rejected: list[QcJobRejection] = []
    pending: list[str] = []
    for job in payload.jobs:
        reason = _reject_reason(job)
        if reason is not None:
            rejected.append(QcJobRejection(job_id=job.job_id, reason=reason))
            continue
        create_schema = VoiceQcJobCreateSchema(
            job_id=job.job_id,
            batch_id=payload.batch_id,
            result_id=job.result_id,
            interaction_id=job.interaction_id,
            call_id=job.call_id or job.input.call_id,
            bus_team_id=job.input.bus_team_id,
            callback_url=payload.callback_url or job.input.callback_url or "",
            tickets=job.input.tickets,
            interaction=job.input.interaction,
            assignment_context=job.input.assignment_context,
            recording=job.input.recording,
            options=job.input.options,
            scoring_policy=job.input.scoring_policy,
        )
        snapshot, created = await JOB_SERVICE.accept_job(create_schema)
        accepted += 1
        if created or snapshot.status == VOICE_QC_JOB_QUEUED:
            pending.append(job.job_id)
    receipt = QcBatchReceipt(data=QcBatchReceiptData(accepted=accepted, rejected=rejected))
    return receipt, pending


async def run_qc_job(job_id: str) -> None:
    """后台任务入口：延迟导入执行器，避免 modules_api 与业务模块循环导入。

    Args:
        job_id: 待执行的质检任务 ID。
    """
    from app.modules.voice.qc_job.runner import run_qc_job as execute_qc_job

    await execute_qc_job(job_id)


async def qc_job_exists(job_id: str) -> bool:
    """回放前存活校验：任务行还在，或台账回执明确拒收过该 job_id，才回放首次回执。

    被拒收的任务按契约不落 qc_job，但拒收回执本身是有效结论；只查任务行会把它
    当成「业务行被清库带走」而作废台账重跑，丢掉 ``X-Idempotent-Replay``。两者都
    不满足时才返回 False，由幂等依赖作废台账按首次请求重新受理。

    Args:
        job_id: 幂等域 biz_id。

    Returns:
        bool: 是否保留首次回执。
    """
    if await JOB_SERVICE.exists(job_id):
        return True
    result = await lookup_result(scope=SCOPE_JOB, biz_id=job_id)
    if not isinstance(result, dict):
        return False
    body = result.get("body")
    data = body.get("data") if isinstance(body, dict) else None
    rejected = data.get("rejected") if isinstance(data, dict) else None
    if not isinstance(rejected, list):
        return False
    return any(isinstance(item, dict) and item.get("job_id") == job_id for item in rejected)


async def _load_result_payload(job_id: str) -> dict[str, Any] | None:
    """取 succeeded 任务的最终结果投影：优先 qc_report.payload，缺失时回退最后一条 succeeded 回调台账。"""
    async with async_session_factory() as session:
        report = await VoiceQcReportCRUD(session).get(job_id=job_id)
        if report is not None and isinstance(report.payload, dict) and report.payload:
            return dict(report.payload)
        ledger = await VoiceQcCallbackLedgerCRUD(session).latest_of_kind(
            job_id=job_id, kind=CALLBACK_KIND_SUCCEEDED
        )
        if ledger is None or not isinstance(ledger.request_payload, dict):
            return None
        result = ledger.request_payload.get("result")
        return dict(result) if isinstance(result, dict) else None


async def query_qc_job_status(job_id: str) -> QcJobStatusData | None:
    """按 job_id 查询任务状态；succeeded 带完整 result，failed 带失败码与说明。

    查询前先做一次惰性看门狗：running 任务的在途步骤超时会被改判 JOB_TIMEOUT。

    Args:
        job_id: 质检任务业务主键。

    Returns:
        QcJobStatusData | None: 任务状态投影；任务不存在返回 None。
    """
    await JOB_SERVICE.reap_stalled_jobs(job_id=job_id)
    snapshot = await JOB_SERVICE.get_snapshot(job_id)
    if snapshot is None:
        return None
    data = QcJobStatusData(
        job_id=snapshot.job_id,
        result_id=snapshot.result_id,
        batch_id=snapshot.batch_id,
        interaction_id=snapshot.interaction_id,
        status=snapshot.status,
    )
    if snapshot.status == VOICE_QC_JOB_SUCCEEDED:
        data.progress = 100
        data.result = await _load_result_payload(job_id)
    elif snapshot.status == VOICE_QC_JOB_FAILED:
        data.error_code = snapshot.error_code
        data.error_message = snapshot.error_message
    return data


def _build_rule_test_snapshot(payload: QcRuleTestRequest) -> VoiceQcJobSnapshot:
    """把试跑请求投影成与正式链路同形状的内存快照（不落库，转写由试跑编排按需补齐）。"""
    test_input = payload.input
    interaction = test_input.interaction.model_dump(mode="json")
    tickets = [ticket.model_dump(mode="json") for ticket in test_input.tickets]
    recording: dict[str, Any] | None = None
    if test_input.recordings:
        recording = test_input.recordings[0].model_dump(mode="json")
        # Q-14：可读取录音 URL 优先非空 oss_url，其次 udesk_url，均无则 null
        recording["url"] = (
            recording.get("oss_url") or recording.get("udesk_url") or recording.get("url")
        )
    recording_call_id = recording.get("call_id") if recording else None
    call_id = interaction.get("call_id") or recording_call_id
    bus_team_id = interaction.get("bus_team_id")
    return VoiceQcJobSnapshot(
        job_id=f"qc06-{payload.interaction_id}",
        batch_id="",
        result_id="",
        interaction_id=payload.interaction_id,
        call_id=str(call_id) if call_id else None,
        bus_team_id=bus_team_id if isinstance(bus_team_id, int) else payload.config.team_id,
        status="",
        attempt=0,
        error_code=None,
        error_message=None,
        callback_url="",
        tickets=tickets,
        interaction=interaction,
        assignment_context=[],
        recording=recording,
        options={"language": "zh-CN"},
        transcript=None,
        rule_release_id=None,
        rule_set_snapshot=None,
        scoring_policy=None,
    )


def _build_rule_test_rule(payload: QcRuleTestRequest) -> dict[str, Any]:
    """把试跑单条规则配置投影成 rule_judge 认的冻结规则形状（标准分满分 100）。"""
    config = payload.config
    return {
        "rule_id": "",
        "version_no": "V1.0",
        "name": config.name or "",
        "kind": config.kind,
        "category_id": config.category,
        "scenarios": list(config.scenarios),
        "max_score": 100.0,
        "config": config.model_dump(mode="json", exclude_none=True, by_alias=True),
    }


def _project_rule_test_result(result: dict[str, Any]) -> QcRuleTestResult:
    """把 rule_judge 的三态结果投影成试跑四态：仅 scored 带 raw_score 与 evidence。"""
    status = str(result.get("status") or "")
    reason = str(result.get("reason") or "")
    if status == "scored":
        evidence = [
            QcEvidence.model_validate(item)
            for item in (result.get("evidence") or [])
            if isinstance(item, dict)
        ]
        return QcRuleTestResult(
            status="scored", raw_score=result.get("raw_score"), reason=reason, evidence=evidence
        )
    if status == "missing":
        return QcRuleTestResult(status="missing", reason=reason, evidence=[])
    if status == "not_applicable":
        return QcRuleTestResult(status="not_applicable", reason=reason, evidence=[])
    return QcRuleTestResult(
        status="failed", reason=reason or RULE_JUDGE_FAILED_MESSAGE, evidence=[]
    )


def _needs_rule_test_transcription(job: VoiceQcJobSnapshot) -> bool:
    """判断 06 试跑是否需要先同步下载录音并转写。

    仅当请求带录音、录音态为 ``ready`` 且快照尚无转写文本时执行；无录音或
    pending/downloading/failed/no_recording 等空录音态沿用既有口径跳过下载与转写。

    Args:
        job: 由试跑请求投影出的内存任务快照。

    Returns:
        bool: 是否走与正式链路相同的下载 → ASR 路径。
    """
    recording = job.recording
    if not recording or (job.transcript or "").strip():
        return False
    status = str(recording.get("status") or "").strip().lower()
    return status == _RULE_TEST_READY_RECORDING_STATUS


def _rule_test_recording_failure(code: str) -> QcRuleTestResult:
    """把录音/转写错误码投影成 06 四态 ``failed``，reason 固定为「码值：文案」。"""
    return QcRuleTestResult(status="failed", reason=RecordingError(code).formatted, evidence=[])


async def _fill_rule_test_transcript(
    job: VoiceQcJobSnapshot,
) -> tuple[VoiceQcJobSnapshot, QcRuleTestResult | None]:
    """按需同步下载录音并转写：成功把转写补进快照，失败投影为四态 ``failed``。

    临时文件由 ``download_and_transcribe`` 在结束（含失败）时清理；意外异常同样
    投影为录音下载失败，避免同步试跑把接口拖垮。

    Args:
        job: 试跑内存快照（recording 为请求录音引用字典）。

    Returns:
        tuple[VoiceQcJobSnapshot, QcRuleTestResult | None]:
            转写补齐后的快照（跳过时原样返回）+ 失败投影（成功或跳过时为 None）。
    """
    if not _needs_rule_test_transcription(job):
        return job, None
    try:
        transcript = await download_and_transcribe(job.recording or {})
    except RecordingError as exc:
        logger.info("qc06 试跑录音下载或转写失败：job_id={} error={}", job.job_id, exc.code)
        return job, _rule_test_recording_failure(exc.code)
    except Exception as exc:  # noqa: BLE001 同步试跑任何意外失败都只投影 failed，不拖垮接口
        logger.warning("qc06 试跑录音处理异常：job_id={} error={}", job.job_id, exc)
        return job, _rule_test_recording_failure(AUDIO_DOWNLOAD_FAILED)
    return replace(job, transcript=transcript), None


async def test_qc_rule(payload: QcRuleTestRequest) -> QcRuleTestResult:
    """qc06 单规则同步试跑：带可读录音时先同步转写，再复用 qc-rule-judge 判定，不落任何 voice 表。

    Args:
        payload: 已通过契约校验的试跑请求（单条规则配置 + 单通样本）。

    Returns:
        QcRuleTestResult: 四态结果；录音下载/转写失败与模型调用技术失败都投影为 failed，
            场景不可用沿用 503 上抛。
    """
    job = _build_rule_test_snapshot(payload)
    job, recording_failure = await _fill_rule_test_transcript(job)
    if recording_failure is not None:
        return recording_failure
    rule = _build_rule_test_rule(payload)
    assets = await get_agent_runtime().scene(SCENE_QC_RULE_JUDGE)
    language = str((job.options or {}).get("language") or "zh-CN")
    rendered = assets.template.render({"language": language})
    try:
        results = await judge_rules(job, [rule], assets, rendered)
    except RuleJudgeError as exc:
        logger.info("qc06 试跑规则判定失败：job_id={} error={}", job.job_id, exc.code)
        return QcRuleTestResult(status="failed", reason=exc.message, evidence=[])
    return _project_rule_test_result(results[0] if results else {})
