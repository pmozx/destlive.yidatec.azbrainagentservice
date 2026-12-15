"""判定结果子模块（五层：对外资源，qc02/qc03 结果主体）。"""

from .crud import VoiceQcResultCRUD
from .model import VoiceQcResultModel

__all__ = ["VoiceQcResultCRUD", "VoiceQcResultModel"]
