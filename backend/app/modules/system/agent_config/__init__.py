"""智能体配置子模块：模型 + 装配侧读取（管理端写接口与页面不在本轮范围）。"""

from .crud import SystemAgentConfigCRUD
from .model import FOLLOW_PUBLISHED_VERSION, SystemAgentConfigModel

__all__ = [
    "FOLLOW_PUBLISHED_VERSION",
    "SystemAgentConfigCRUD",
    "SystemAgentConfigModel",
]
