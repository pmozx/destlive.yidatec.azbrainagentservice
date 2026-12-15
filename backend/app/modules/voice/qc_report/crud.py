"""单通报告数据层。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcReportModel


class VoiceQcReportCRUD(CRUDBase[VoiceQcReportModel, BaseModel, BaseModel]):
    """单通报告数据层（按团队 / 时间 / 等级筛选在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcReportModel, db=db)
