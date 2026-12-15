"""复核申诉数据层。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceReviewModel


class VoiceReviewCRUD(CRUDBase[VoiceReviewModel, BaseModel, BaseModel]):
    """复核申诉数据层（按 job_id / status 筛选在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceReviewModel, db=db)
