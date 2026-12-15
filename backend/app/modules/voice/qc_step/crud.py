"""语音质检步骤台账数据层（三层：内部支撑，消费方 service 直接调用本 CRUD）。"""

from typing import Any

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcStepModel


class VoiceQcStepCRUD(CRUDBase[VoiceQcStepModel, BaseModel, BaseModel]):
    """步骤台账数据层（按 job 查最近轮次 / 扫超时 running 在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcStepModel, db=db)

    async def finish_if_attempt(
        self, *, job_id: str, attempt: int, step: str, values: dict[str, Any]
    ) -> bool:
        """按 (job_id, attempt, step) 带轮次条件回写一步结束（乐观锁）。

        Args:
            job_id: 关联任务 ID。
            attempt: 调用方持有的执行轮次。
            step: 八步枚举之一。
            values: 要写入的列值（状态、续跑快照、失败原因与结束时间）。

        Returns:
            bool: 命中并更新返回 True；轮次或步骤行不符返回 False。
        """
        result = await self.db.execute(
            update(self.model)
            .where(
                self.model.job_id == job_id,
                self.model.attempt == attempt,
                self.model.step == step,
            )
            .values(**values)
        )
        return bool(result.rowcount)
