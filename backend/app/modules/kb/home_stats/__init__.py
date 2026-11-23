"""首页统计子模块：跨表只读聚合（无独立表，不参与建表与 ``models.py`` 注册）。"""

from .schema import KbHomeStatsOutSchema

__all__ = ["KbHomeStatsOutSchema"]
