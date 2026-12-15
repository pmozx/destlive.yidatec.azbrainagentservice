"""语音质检任务数据层。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcJobModel


class VoiceQcJobCRUD(CRUDBase[VoiceQcJobModel, BaseModel, BaseModel]):
    """语音质检任务数据层（按 job_id 幂等查询与状态推进在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcJobModel, db=db)
