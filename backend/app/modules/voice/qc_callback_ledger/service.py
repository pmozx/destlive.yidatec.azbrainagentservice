"""回调台账管理端只读服务：分页筛选与单次尝试详情（含同 job 全部 attempt 序列）。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import VoiceQcCallbackLedgerCRUD
from .schema import (
    VoiceQcCallbackLedgerDetailOutSchema,
    VoiceQcCallbackLedgerOutSchema,
    VoiceQcCallbackLedgerQueryParam,
)


class VoiceQcCallbackLedgerService:
    """回调台账域只读服务：不提供重推、删除等写操作。"""

    def __init__(self, db: AsyncSession) -> None:
        """绑定会话与回调台账 CRUD。"""
        self.db = db
        self.crud = VoiceQcCallbackLedgerCRUD(db)

    async def page(
        self,
        page: PageRequest,
        search: VoiceQcCallbackLedgerQueryParam | None = None,
    ) -> PageResultSchema[VoiceQcCallbackLedgerOutSchema]:
        """分页查询回调台账，默认按开始时间倒序、主键倒序。

        Args:
            page: 分页与排序请求；没传排序时按开始时间、主键倒序。
            search: 任务 / 回调类型 / 状态 / 目标 URL / 开始时间范围筛选，可叠加。

        Returns:
            PageResultSchema[VoiceQcCallbackLedgerOutSchema]: 回调尝试行投影分页结果。
        """
        return await self.crud.page(
            page.with_default_order([("started_time", "desc"), ("id", "desc")]),
            query=Query.of(search),
            out_schema=VoiceQcCallbackLedgerOutSchema,
        )

    async def detail(self, ledger_id: int) -> VoiceQcCallbackLedgerDetailOutSchema:
        """查询单次回调尝试详情，并带出同一 job 的全部 attempt 序列。

        Args:
            ledger_id: 回调台账行 ID。

        Returns:
            VoiceQcCallbackLedgerDetailOutSchema: 本次尝试完整入出参与同 job attempt 序列（按 attempt 升序）。

        Raises:
            CustomException: 台账行不存在时 404。
        """
        row = await self.crud.get_or_404(id=ledger_id, msg="回调台账记录不存在")
        attempts = await self.crud.get_list(
            order_by=[("attempt", "asc"), ("id", "asc")],
            job_id=row.job_id,
        )
        detail = VoiceQcCallbackLedgerDetailOutSchema.model_validate(row)
        return detail.model_copy(
            update={
                "attempts": [
                    VoiceQcCallbackLedgerOutSchema.model_validate(item) for item in attempts
                ]
            }
        )


__all__ = ["VoiceQcCallbackLedgerService"]
