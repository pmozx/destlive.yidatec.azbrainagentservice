"""单通报告服务骨架：报告装配与查询在后续票据接入。"""

from sqlalchemy.ext.asyncio import AsyncSession

from .crud import VoiceQcReportCRUD


class VoiceQcReportService:
    """单通报告域服务（持有会话与本资源 CRUD，业务动作按票补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = VoiceQcReportCRUD(db)
