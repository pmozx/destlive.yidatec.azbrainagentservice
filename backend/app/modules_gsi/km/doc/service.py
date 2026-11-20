"""GSI 知识文档只读服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import SbpKmDocCRUD
from .schema import SbpKmDocOutSchema, SbpKmDocQueryParam


class SbpKmDocService:
    """``sbp_km_doc`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.crud = SbpKmDocCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpKmDocQueryParam | None = None
    ) -> PageResultSchema[SbpKmDocOutSchema]:
        """分页查询知识文档元数据，未指定排序时按主键升序。"""
        return await self.crud.page(
            page.with_default_order(["id"]),
            query=Query.of(search),
            out_schema=SbpKmDocOutSchema,
        )

    async def detail(self, id: str) -> SbpKmDocOutSchema:
        """查询知识文档元数据详情。"""
        return await self.crud.get_or_404(
            id=id, msg="GSI 知识文档不存在", out_schema=SbpKmDocOutSchema
        )
