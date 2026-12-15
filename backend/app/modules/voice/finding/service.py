"""管理发现服务骨架：发现维护与处理状态跟踪在后续票据接入。"""

from sqlalchemy.ext.asyncio import AsyncSession

from .crud import VoiceFindingCRUD


class VoiceFindingService:
    """管理发现域服务（持有会话与本资源 CRUD，业务动作按票补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = VoiceFindingCRUD(db)
