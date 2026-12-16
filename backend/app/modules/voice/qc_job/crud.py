"""语音质检任务数据层。"""

from typing import Any

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase
from app.core.query import Condition, Query

from .model import VOICE_QC_JOB_QUEUED, VOICE_QC_JOB_RUNNING, VoiceQcJobModel


class VoiceQcJobCRUD(CRUDBase[VoiceQcJobModel, BaseModel, BaseModel]):
    """语音质检任务数据层：带 attempt 条件的更新、未终态列表与原子续跑抢占。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcJobModel, db=db)

    async def update_if_attempt(
        self,
        *,
        job_id: str,
        attempt: int,
        values: dict[str, Any],
        expected_status: str | None = None,
    ) -> bool:
        """带 attempt 条件的更新（乐观锁）：行上的 attempt 不符说明已被新一轮执行接管。

        Args:
            job_id: 业务主键（表上 job_id 唯一）。
            attempt: 调用方持有的执行轮次。
            values: 要写入的列值（可含 None）。
            expected_status: 给出时仅行上状态等于它才更新（看门狗防覆盖已终态任务）。

        Returns:
            bool: 命中并更新返回 True；任务不存在、轮次或状态不符返回 False。
        """
        conditions = [self.model.job_id == job_id, self.model.attempt == attempt]
        if expected_status is not None:
            conditions.append(self.model.status == expected_status)
        result = await self.db.execute(
            update(self.model).where(*conditions).values(**values)
        )
        return bool(result.rowcount)

    async def list_unfinished(self) -> list[VoiceQcJobModel]:
        """列出全部未终态（queued / running）任务，按行 id 升序（启动清扫用）。

        Returns:
            list[VoiceQcJobModel]: 未终态任务行；全部已结案时为空列表。
        """
        rows = await self.get_list(
            query=Query.empty().with_condition(
                "status", Condition.in_((VOICE_QC_JOB_QUEUED, VOICE_QC_JOB_RUNNING))
            ),
            order_by=[("id", "asc")],
        )
        return list(rows)

    async def claim_resume(self, *, job_id: str, expected_attempt: int) -> bool:
        """原子抢占一轮续跑：命中则 attempt+1 并回到 queued（清上一轮错误与终结时间）。

        Args:
            job_id: 业务主键。
            expected_attempt: 调用方读到的当前轮次；行上轮次或未终态不匹配则不抢占。

        Returns:
            bool: 抢占成功返回 True；已被其他恢复者接管或已终态返回 False。
        """
        result = await self.db.execute(
            update(self.model)
            .where(
                self.model.job_id == job_id,
                self.model.attempt == expected_attempt,
                self.model.status.in_((VOICE_QC_JOB_QUEUED, VOICE_QC_JOB_RUNNING)),
            )
            .values(
                attempt=self.model.attempt + 1,
                status=VOICE_QC_JOB_QUEUED,
                error_code=None,
                error_message=None,
                finished_time=None,
            )
        )
        return bool(result.rowcount)
