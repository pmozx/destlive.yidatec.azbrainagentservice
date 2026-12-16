"""出站回调台账子模块（五层：对外资源，管理台只读回调台账列表与详情）。"""

from .crud import VoiceQcCallbackLedgerCRUD
from .model import VoiceQcCallbackLedgerModel

__all__ = ["VoiceQcCallbackLedgerCRUD", "VoiceQcCallbackLedgerModel"]
