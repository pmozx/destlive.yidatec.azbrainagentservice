"""语音质检任务子模块（五层：对外资源，qc01/qc02 落点）。"""

from .crud import VoiceQcJobCRUD
from .model import VoiceQcJobModel

__all__ = ["VoiceQcJobCRUD", "VoiceQcJobModel"]
