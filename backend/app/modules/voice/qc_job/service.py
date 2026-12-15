"""语音质检任务服务：受理落库、快照读取与带 attempt 乐观锁的状态推进。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.database import async_session_factory
from app.core.logger import logger
from app.modules.voice.qc_job.crud import VoiceQcJobCRUD
from app.modules.voice.qc_job.model import (
    VOICE_QC_JOB_FAILED,
    VOICE_QC_JOB_RUNNING,
    VOICE_QC_JOB_SUCCEEDED,
    VoiceQcJobModel,
)
from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema


@dataclass(frozen=True)
class VoiceQcJobSnapshot:
    """质检任务的只读快照（脱离会话，供后台流水线与回执拼装使用）。"""

    job_id: str
    batch_id: str
    result_id: str
    interaction_id: str
    call_id: str | None
    bus_team_id: int
    status: str
    attempt: int
    error_code: str | None
    error_message: str | None
    callback_url: str
    tickets: list[dict[str, Any]]
    interaction: dict[str, Any]
    assignment_context: list[dict[str, Any]]
    recording: dict[str, Any] | None
    options: dict[str, Any] | None
    transcript: str | None
    rule_release_id: str | None
    rule_set_snapshot: dict[str, Any] | None
    scoring_policy: str | None


class VoiceQcJobService:
    """语音质检任务域服务：每个方法自开会话并善事务，不持有长连接。"""

    async def accept_job(self, data: VoiceQcJobCreateSchema) -> tuple[VoiceQcJobSnapshot, bool]:
        """受理一条任务：同 job_id 已存在则复用原行（幂等），否则新建 queued 行。

        Args:
            data: qc01 投影后的入库字段。

        Returns:
            tuple[VoiceQcJobSnapshot, bool]: 任务快照 + 是否为本次新建。
        """
        async with async_session_factory() as session, session.begin():
            crud = VoiceQcJobCRUD(session)
            existing = await crud.get(job_id=data.job_id)
            if existing is not None:
                return self._snapshot(existing), False
            created = await crud.create(data=data)
            return self._snapshot(created), True

    async def get_snapshot(self, job_id: str) -> VoiceQcJobSnapshot | None:
        """按 job_id 读取任务快照。

        Args:
            job_id: 业务主键。

        Returns:
            VoiceQcJobSnapshot | None: 快照；任务不存在返回 None。
        """
        async with async_session_factory() as session:
            row = await VoiceQcJobCRUD(session).get(job_id=job_id)
            return self._snapshot(row) if row is not None else None

    async def exists(self, job_id: str) -> bool:
        """判断任务行是否存在（幂等回放前存活校验用）。

        Args:
            job_id: 业务主键。

        Returns:
            bool: 是否存在。
        """
        async with async_session_factory() as session:
            return await VoiceQcJobCRUD(session).exists(job_id=job_id)

    async def mark_running(self, job_id: str, *, attempt: int) -> bool:
        """把任务置为 running（带 attempt 乐观锁）。

        Args:
            job_id: 业务主键。
            attempt: 调用方持有的执行轮次。

        Returns:
            bool: 命中并更新返回 True。
        """
        return await self._update(job_id, attempt=attempt, status=VOICE_QC_JOB_RUNNING)

    async def update_fields(self, job_id: str, *, attempt: int, **values: Any) -> bool:
        """带 attempt 乐观锁的任意字段更新（选版结果等）。

        Args:
            job_id: 业务主键。
            attempt: 调用方持有的执行轮次。
            **values: 要写入的列值（可含 None）。

        Returns:
            bool: 命中并更新返回 True。
        """
        return await self._update(job_id, attempt=attempt, **values)

    async def complete(self, job_id: str, *, attempt: int) -> bool:
        """任务成功收尾：置 succeeded、清空错误并写终结时间。

        Args:
            job_id: 业务主键。
            attempt: 调用方持有的执行轮次。

        Returns:
            bool: 命中并更新返回 True。
        """
        return await self._update(
            job_id,
            attempt=attempt,
            status=VOICE_QC_JOB_SUCCEEDED,
            error_code=None,
            error_message=None,
            finished_time=datetime.now(UTC),
        )

    async def fail(self, job_id: str, *, attempt: int, error_code: str, error_message: str) -> bool:
        """任务失败收尾：置 failed、写失败码与说明并写终结时间。

        Args:
            job_id: 业务主键。
            attempt: 调用方持有的执行轮次。
            error_code: 任务级失败码（v3 码表）。
            error_message: 失败说明（对外文案）。

        Returns:
            bool: 命中并更新返回 True。
        """
        return await self._update(
            job_id,
            attempt=attempt,
            status=VOICE_QC_JOB_FAILED,
            error_code=error_code,
            error_message=error_message,
            finished_time=datetime.now(UTC),
        )

    async def _update(self, job_id: str, *, attempt: int, **values: Any) -> bool:
        """自开会话执行带 attempt 条件的更新；未命中只告警不抛错。"""
        async with async_session_factory() as session, session.begin():
            updated = await VoiceQcJobCRUD(session).update_if_attempt(
                job_id=job_id, attempt=attempt, values=values
            )
        if not updated:
            logger.warning(
                "qc_job 乐观锁更新未命中（任务不存在或已被新一轮接管）：job_id={} attempt={}",
                job_id,
                attempt,
            )
        return updated

    @staticmethod
    def _snapshot(row: VoiceQcJobModel) -> VoiceQcJobSnapshot:
        """把 ORM 行摊成脱离会话的只读快照（JSONB 列做浅拷贝）。"""
        return VoiceQcJobSnapshot(
            job_id=row.job_id,
            batch_id=row.batch_id,
            result_id=row.result_id,
            interaction_id=row.interaction_id,
            call_id=row.call_id,
            bus_team_id=row.bus_team_id,
            status=row.status,
            attempt=row.attempt,
            error_code=row.error_code,
            error_message=row.error_message,
            callback_url=row.callback_url,
            tickets=[dict(item) for item in (row.tickets or [])],
            interaction=dict(row.interaction or {}),
            assignment_context=[dict(item) for item in (row.assignment_context or [])],
            recording=dict(row.recording) if row.recording is not None else None,
            options=dict(row.options) if row.options is not None else None,
            transcript=row.transcript,
            rule_release_id=row.rule_release_id,
            rule_set_snapshot=dict(row.rule_set_snapshot) if row.rule_set_snapshot is not None else None,
            scoring_policy=row.scoring_policy,
        )
