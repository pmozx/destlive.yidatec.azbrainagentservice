"""GSI 职级只读服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import SbpSysRankCRUD
from .schema import SbpSysRankOutSchema, SbpSysRankQueryParam


class SbpSysRankService:
    """``sbp_sys_rank`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.crud = SbpSysRankCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpSysRankQueryParam | None = None
    ) -> PageResultSchema[SbpSysRankOutSchema]:
        """分页查询职级，未指定排序时按 ``sort_no`` 升序。"""
        return await self.crud.page(
            page.with_default_order(["sort_no", "id"]),
            query=Query.of(search),
            out_schema=SbpSysRankOutSchema,
        )

    async def detail(self, id: int) -> SbpSysRankOutSchema:
        """查询职级详情。"""
        return await self.crud.get_or_404(
            id=id, msg="GSI 职级不存在", out_schema=SbpSysRankOutSchema
        )
