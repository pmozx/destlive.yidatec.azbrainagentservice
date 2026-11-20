"""GSI FAQ 审批快照只读服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import SbpFaqRecordCRUD
from .schema import (
    SbpFaqRecordDetailOutSchema,
    SbpFaqRecordOutSchema,
    SbpFaqRecordQueryParam,
)


class SbpFaqRecordService:
    """``sbp_faq_record`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.crud = SbpFaqRecordCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpFaqRecordQueryParam | None = None
    ) -> PageResultSchema[SbpFaqRecordOutSchema]:
        """分页查询审批快照（列表不返回 snapshot_json 大字段），未指定排序时按主键升序。"""
        return await self.crud.page(
            page.with_default_order(["id"]),
            query=Query.of(search),
            out_schema=SbpFaqRecordOutSchema,
        )

    async def detail(self, id: str) -> SbpFaqRecordDetailOutSchema:
        """查询审批快照详情（含 snapshot_json）。"""
        return await self.crud.get_or_404(
            id=id,
            msg="GSI FAQ 审批快照不存在",
            out_schema=SbpFaqRecordDetailOutSchema,
        )
