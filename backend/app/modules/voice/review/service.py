"""复核申诉服务骨架：申诉发起与决定流在后续票据接入。"""

from sqlalchemy.ext.asyncio import AsyncSession

from .crud import VoiceReviewCRUD


class VoiceReviewService:
    """复核申诉域服务（持有会话与本资源 CRUD，业务动作按票补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = VoiceReviewCRUD(db)
