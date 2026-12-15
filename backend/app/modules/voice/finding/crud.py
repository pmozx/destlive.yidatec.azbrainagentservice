"""管理发现数据层。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceFindingModel


class VoiceFindingCRUD(CRUDBase[VoiceFindingModel, BaseModel, BaseModel]):
    """管理发现数据层（按状态 / 严重度筛选在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceFindingModel, db=db)
