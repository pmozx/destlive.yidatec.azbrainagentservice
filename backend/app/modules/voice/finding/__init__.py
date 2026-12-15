"""管理发现子模块（五层：对外资源，管理台四层报告体系的管理层）。"""

from .crud import VoiceFindingCRUD
from .model import VoiceFindingModel

__all__ = ["VoiceFindingCRUD", "VoiceFindingModel"]
