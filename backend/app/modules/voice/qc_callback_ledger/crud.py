"""出站回调台账数据层（五层：对外资源，管理台只读接口经 service 调用本 CRUD）。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcCallbackLedgerModel


class VoiceQcCallbackLedgerCRUD(CRUDBase[VoiceQcCallbackLedgerModel, BaseModel, BaseModel]):
    """回调台账数据层（每 job 全局递增 attempt，重试与补偿查询按需读取）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcCallbackLedgerModel, db=db)

    async def max_attempt(self, *, job_id: str) -> int:
        """取某任务台账已用的最大 attempt（无行时为 0）。

        Args:
            job_id: 关联的质检任务 ID。

        Returns:
            int: 已落库的最大 attempt 序号；无记录为 0。
        """
        rows = await self.get_list(order_by=[("attempt", "desc")], limit=1, job_id=job_id)
        return int(rows[0].attempt) if rows else 0

    async def latest_of_kind(self, *, job_id: str, kind: str) -> VoiceQcCallbackLedgerModel | None:
        """取某任务指定回调类型中 attempt 最大的一行（qc02 补偿兜底）。

        Args:
            job_id: 关联的质检任务 ID。
            kind: 回调类型（accepted/running/succeeded/failed/partial）。

        Returns:
            VoiceQcCallbackLedgerModel | None: 最新一行；不存在返回 None。
        """
        rows = await self.get_list(
            order_by=[("attempt", "desc")], limit=1, job_id=job_id, callback_kind=kind
        )
        return rows[0] if rows else None
