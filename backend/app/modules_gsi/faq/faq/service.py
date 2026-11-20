"""GSI FAQ 主记录只读服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import SbpFaqCRUD
from .schema import SbpFaqOutSchema, SbpFaqQueryParam


class SbpFaqService:
    """``sbp_faq`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.crud = SbpFaqCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpFaqQueryParam | None = None
    ) -> PageResultSchema[SbpFaqOutSchema]:
        """分页查询 FAQ 主记录，未指定排序时按主键升序。"""
        return await self.crud.page(
            page.with_default_order(["id"]),
            query=Query.of(search),
            out_schema=SbpFaqOutSchema,
        )

    async def detail(self, id: str) -> SbpFaqOutSchema:
        """查询 FAQ 主记录详情。"""
        return await self.crud.get_or_404(
            id=id, msg="GSI FAQ 不存在", out_schema=SbpFaqOutSchema
        )
