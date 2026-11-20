"""智能体配置数据层。"""

from collections.abc import Sequence

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import SystemAgentConfigModel


class SystemAgentConfigCRUD(CRUDBase[SystemAgentConfigModel, BaseModel, BaseModel]):
    """智能体配置数据层（写接口不在本轮范围，只提供装配侧的读）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=SystemAgentConfigModel, db=db)

    async def list_active(self) -> Sequence[SystemAgentConfigModel]:
        """全部启用行（装配侧取数用）：按排序号、主键升序，保证默认智能体的选择稳定。"""
        sql = (
            select(self.model)
            .where(self.model.enabled.is_(True))
            .order_by(self.model.sort.asc(), self.model.id.asc())
        )
        result = await self.db.execute(sql)
        return result.scalars().all()


__all__ = ["SystemAgentConfigCRUD"]
