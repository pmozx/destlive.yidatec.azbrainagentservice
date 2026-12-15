"""语音质检测定结果数据层。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcResultModel


class VoiceQcResultCRUD(CRUDBase[VoiceQcResultModel, BaseModel, BaseModel]):
    """判定结果数据层（按 job_id / result_id 的查询在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcResultModel, db=db)
