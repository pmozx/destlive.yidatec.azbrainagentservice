"""语音质检步骤台账数据层（三层：内部支撑，消费方 service 直接调用本 CRUD）。"""

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import (
    STEP_RUNNING,
    VoiceQcStepModel,
)


class VoiceQcStepCRUD(CRUDBase[VoiceQcStepModel, BaseModel, BaseModel]):
    """步骤台账数据层：按轮次回读、乐观锁回写与看门狗超时扫描。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcStepModel, db=db)

    async def list_by_job_attempt(self, job_id: str, *, attempt: int) -> list[VoiceQcStepModel]:
        """按执行顺序（seq 升序）列出指定轮次的一步一行台账。

        Args:
            job_id: 关联任务 ID。
            attempt: 要回读的执行轮次。

        Returns:
            list[VoiceQcStepModel]: 该轮次的步骤行；无行时为空列表。
        """
        rows = await self.get_list(
            job_id=job_id,
            attempt=attempt,
            order_by=[("seq", "asc"), ("id", "asc")],
        )
        return list(rows)

    async def finish_if_attempt(
        self,
        *,
        job_id: str,
        attempt: int,
        step: str,
        values: dict[str, Any],
        expected_status: str | None = None,
    ) -> bool:
        """按 (job_id, attempt, step) 带轮次与可选当前状态条件回写一步结束（乐观锁）。

        Args:
            job_id: 关联任务 ID。
            attempt: 调用方持有的执行轮次。
            step: 八步枚举之一。
            values: 要写入的列值（状态、续跑快照、失败原因与结束时间）。
            expected_status: 给出时仅行上状态等于它才更新（看门狗防覆盖已结束步骤）。

        Returns:
            bool: 命中并更新返回 True；轮次、步骤行或状态不符返回 False。
        """
        conditions = [
            self.model.job_id == job_id,
            self.model.attempt == attempt,
            self.model.step == step,
        ]
        if expected_status is not None:
            conditions.append(self.model.status == expected_status)
        result = await self.db.execute(
            update(self.model).where(*conditions).values(**values)
        )
        return bool(result.rowcount)

    async def stalled_step(self, job_id: str, *, timeout_seconds: float) -> VoiceQcStepModel | None:
        """返回该任务最早一条「running 且已超过阈值」的步骤；没有则 None。

        Args:
            job_id: 关联任务 ID。
            timeout_seconds: 允许无进展的最长秒数，超过即视为超时。

        Returns:
            VoiceQcStepModel | None: 最早的超时步骤行；没有超时步骤返回 None。
        """
        deadline = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
        rows = await self.get_list(
            job_id=job_id,
            status=STEP_RUNNING,
            order_by=[("started_time", "asc"), ("id", "asc")],
            limit=1,
            raw_filters=[
                self.model.started_time.isnot(None),
                self.model.started_time < deadline,
            ],
        )
        return rows[0] if rows else None

    async def list_stalled_running(
        self, *, timeout_seconds: float, limit: int = 100
    ) -> list[VoiceQcStepModel]:
        """全局扫描 running 且已超过阈值的步骤（走 status='running' 部分索引）。

        Args:
            timeout_seconds: 允许无进展的最长秒数。
            limit: 单次最多返回的步骤行数。

        Returns:
            list[VoiceQcStepModel]: 超时步骤行，按开始时间升序。
        """
        deadline = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
        rows = await self.get_list(
            status=STEP_RUNNING,
            order_by=[("started_time", "asc"), ("id", "asc")],
            limit=limit,
            raw_filters=[
                self.model.started_time.isnot(None),
                self.model.started_time < deadline,
            ],
        )
        return list(rows)
