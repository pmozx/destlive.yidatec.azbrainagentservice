"""语音质检任务服务骨架：qc01 受理、qc02 查询、qc06 试跑与流水线驱动在后续票据接入。"""

from sqlalchemy.ext.asyncio import AsyncSession

from .crud import VoiceQcJobCRUD


class VoiceQcJobService:
    """语音质检任务域服务（持有会话与本资源 CRUD，业务动作按票补齐）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = VoiceQcJobCRUD(db)
