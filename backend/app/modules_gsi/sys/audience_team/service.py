"""GSI 受众团队只读服务。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query

from .crud import SbpSysAudienceTeamCRUD
from .schema import SbpSysAudienceTeamOutSchema, SbpSysAudienceTeamQueryParam


class SbpSysAudienceTeamService:
    """``sbp_sys_audience_team`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.crud = SbpSysAudienceTeamCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpSysAudienceTeamQueryParam | None = None
    ) -> PageResultSchema[SbpSysAudienceTeamOutSchema]:
        """分页查询受众团队，未指定排序时按主键升序。"""
        return await self.crud.page(
            page.with_default_order(["id"]),
            query=Query.of(search),
            out_schema=SbpSysAudienceTeamOutSchema,
        )

    async def detail(self, id: int) -> SbpSysAudienceTeamOutSchema:
        """查询受众团队详情。"""
        return await self.crud.get_or_404(
            id=id, msg="GSI 受众团队不存在", out_schema=SbpSysAudienceTeamOutSchema
        )
