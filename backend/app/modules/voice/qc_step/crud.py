"""语音质检步骤台账数据层（三层：内部支撑，消费方 service 直接调用本 CRUD）。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcStepModel


class VoiceQcStepCRUD(CRUDBase[VoiceQcStepModel, BaseModel, BaseModel]):
    """步骤台账数据层（按 job 查最近轮次 / 扫超时 running 在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcStepModel, db=db)
