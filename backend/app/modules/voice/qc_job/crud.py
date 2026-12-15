"""语音质检任务数据层。"""

from typing import Any

from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcJobModel


class VoiceQcJobCRUD(CRUDBase[VoiceQcJobModel, BaseModel, BaseModel]):
    """语音质检任务数据层（按 job_id 幂等查询与状态推进在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcJobModel, db=db)

    async def update_if_attempt(self, *, job_id: str, attempt: int, values: dict[str, Any]) -> bool:
        """带 attempt 条件的更新（乐观锁）：行上的 attempt 不符说明已被新一轮执行接管。

        Args:
            job_id: 业务主键（表上 job_id 唯一）。
            attempt: 调用方持有的执行轮次。
            values: 要写入的列值（可含 None）。

        Returns:
            bool: 命中并更新返回 True；任务不存在或轮次不符返回 False。
        """
        result = await self.db.execute(
            update(self.model)
            .where(self.model.job_id == job_id, self.model.attempt == attempt)
            .values(**values)
        )
        return bool(result.rowcount)
