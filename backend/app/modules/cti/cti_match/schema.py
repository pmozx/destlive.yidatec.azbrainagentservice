"""座席辅助 CTI 匹配领域模型：目录条目与进程内不可变快照（ADR-0016）。"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class CtiCatalogEntry:
    """CTI 目录条目：七个契约字段 + 供向量化的拼装文本。

    ``embedding_text`` 只用于目录向量化与匹配，不对外输出；七字段按 GSI 接口 02
    原值保存（``info_id`` 保留字符串与前导零，``cti`` 不拆分、不做映射）。
    """

    info_id: str
    app_name: str
    description: str
    cti: str
    category: str
    sub_category: str
    configuration_item: str
    embedding_text: str = ""


@dataclass(frozen=True, slots=True)
class CtiCatalogSnapshot:
    """CTI 目录进程内快照：整批原子替换，读者只持本地引用。

    快照冻结后不再修改：``entries`` 与 ``vectors`` 同序同长，``vectors`` 是 float32
    量化的只读向量矩阵；``fetched_at`` 为墙钟 UTC 成功时刻（30 分钟陈旧判据），
    ``fetched_mono`` 为 ``time.monotonic()`` 刷新时刻（5 分钟节拍判据，防时钟跳变），
    ``revision`` 为成功刷新版本号（日志 / 测试观测用）。
    """

    entries: tuple[CtiCatalogEntry, ...]
    vectors: tuple[tuple[float, ...], ...]
    fetched_at: datetime
    fetched_mono: float
    revision: int

    def __post_init__(self) -> None:
        """校验条目与向量矩阵同序同长，避免半成品快照对外可见。"""
        if len(self.entries) != len(self.vectors):
            raise ValueError(
                f"目录条目数与向量行数不一致：entries={len(self.entries)} vectors={len(self.vectors)}"
            )


@dataclass(frozen=True, slots=True)
class CtiMatchCandidate:
    """单条匹配候选：目录编号原样保留（含前导零）与 0–100 的整型匹配度。"""

    info_id: str
    percent: int


@dataclass(frozen=True, slots=True)
class CtiMatchResult:
    """一次匹配的结果数据：请求编号原样回显与已过滤、排序、去重截断的候选。"""

    request_id: str
    matches: tuple[CtiMatchCandidate, ...]
