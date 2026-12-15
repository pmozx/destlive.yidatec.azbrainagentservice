"""出站回调台账数据层（三层：内部支撑，消费方 service 直接调用本 CRUD）。"""

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_crud import CRUDBase

from .model import VoiceQcCallbackLedgerModel


class VoiceQcCallbackLedgerCRUD(CRUDBase[VoiceQcCallbackLedgerModel, BaseModel, BaseModel]):
    """回调台账数据层（重试计数与 exhausted 扫描在后续票据按需补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(model=VoiceQcCallbackLedgerModel, db=db)
