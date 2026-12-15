"""qc01 批量受理编排：逐条校验收拒口径、落 qc_job 权威行、派生待执行任务。"""

from app.core.logger import logger
from app.modules.voice.qc_job.model import VOICE_QC_JOB_QUEUED
from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema
from app.modules.voice.qc_job.service import VoiceQcJobService

from .schema import QcBatchReceipt, QcBatchReceiptData, QcBatchRequest, QcJobRef, QcJobRejection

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

JOB_SERVICE = VoiceQcJobService()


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
    """回放前存活校验：任务行还在才回放；被清库 / 迁库带走时作废台账重新受理。

    Args:
        job_id: 幂等域 biz_id。

    Returns:
        bool: 任务行是否存在。
    """
    return await JOB_SERVICE.exists(job_id)
