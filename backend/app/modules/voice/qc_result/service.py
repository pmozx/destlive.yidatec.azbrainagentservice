"""语音质检测定结果服务骨架：结果装配与查询在后续票据接入。"""

from sqlalchemy.ext.asyncio import AsyncSession

from .crud import VoiceQcResultCRUD


class VoiceQcResultService:
    """判定结果域服务（持有会话与本资源 CRUD，业务动作按票补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = VoiceQcResultCRUD(db)
