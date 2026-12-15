"""单通报告子模块（五层：对外资源，管理台单通报告展示层）。"""

from .crud import VoiceQcReportCRUD
from .model import VoiceQcReportModel

__all__ = ["VoiceQcReportCRUD", "VoiceQcReportModel"]
