"""出站回调台账子模块（三层：内部支撑，不映射对外接口）。"""

from .crud import VoiceQcCallbackLedgerCRUD
from .model import VoiceQcCallbackLedgerModel

__all__ = ["VoiceQcCallbackLedgerCRUD", "VoiceQcCallbackLedgerModel"]
