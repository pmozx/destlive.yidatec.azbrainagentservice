"""GSI 用户档案只读服务。"""

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.exceptions import CustomException
from app.core.query import PageRequest, Query
from app.modules_gsi.sys.org.service import SbpSysOrgService

from .crud import SbpSysUserCRUD
from .schema import SbpSysUserOutSchema, SbpSysUserQueryParam


class SbpSysUserService:
    """``sbp_sys_user`` 查询服务，不包含任何写逻辑。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = SbpSysUserCRUD(db)

    async def page(
        self, page: PageRequest, search: SbpSysUserQueryParam | None = None
    ) -> PageResultSchema[SbpSysUserOutSchema]:
        """分页查询用户档案（带职级名称、组织/团队归属数）。

        ``org_id`` / ``include_sub`` / ``team_id`` 不是 ``sbp_sys_user`` 的列，
        用 ``Query.take`` 摘出来单独处理——留在条件里会被当成未知字段跳过，
        变成「看着加了筛选条件却全量返回」。
        """
        query, org_id = Query.of(search).take("org_id")
        query, include_sub = query.take("include_sub")
        query, team_id = query.take("team_id")

        org_ids = None
        if org_id is not None:
            root_id = int(org_id)
            org_ids = (
                await SbpSysOrgService(self.db).subtree_ids(root_id)
                if include_sub
                else [root_id]
            )

        rows, total = await self.crud.page_with_relations(
            page,
            query=query,
            org_ids=org_ids,
            team_id=int(team_id) if team_id is not None else None,
        )
        return page.result(total, [SbpSysUserOutSchema.model_validate(row) for row in rows])

    async def detail(self, id: int) -> SbpSysUserOutSchema:
        """查询用户档案详情（带职级名称）。"""
        row = await self.crud.get_with_rank(id)
        if row is None:
            raise CustomException(
                msg="GSI 用户不存在", status_code=status.HTTP_404_NOT_FOUND
            )
        return SbpSysUserOutSchema.model_validate(row)
