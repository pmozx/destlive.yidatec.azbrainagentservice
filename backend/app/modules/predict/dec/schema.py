"""AI 预测决策域模型：03 配置快照、04 事实快照与判定结果（frozen 强类型）。

03/04 响应结构非法由 ``facts.py`` 按 503 处理；本模块只负责字段约束与默认值。
规则里的 ``field`` / ``op`` / ``action`` / ``source`` 与节点 ``completion`` 保持普通字符串，
留给引擎按 D-09 告警并停推对应节点，而不是把整份快照判成结构非法。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: 判断 ``as_of`` / 纯日期的统一业务时区（DC-04：Asia/Shanghai 自然日）
SHANGHAI_TZ = timezone(timedelta(hours=8))


class _FrozenModel(BaseModel):
    """冻结模型基类：快照解析后不可变；03/04 应答多出的未知字段忽略。"""

    model_config = ConfigDict(frozen=True, extra="ignore")


class DecAttachment(_FrozenModel):
    """节点附件：只保留引用与名称，AI 不下载、不回传。"""

    file_ref: str
    name: str


class DecStage(_FrozenModel):
    """旅程阶段：``order`` 决定当前阶段选择与卡片排序。"""

    id: str
    name: str
    order: int


class DecJourneyTemplate(_FrozenModel):
    """旅程模板：含适用范围与有序阶段列表。"""

    id: str
    name: str
    department_scope: list[str] = Field(default_factory=list)
    position_scope: list[str] = Field(default_factory=list)
    stages: list[DecStage]


class DecNode(_FrozenModel):
    """旅程节点：``completion`` 为普通字符串，未知值由引擎告警并停推。"""

    id: str
    journey_id: str
    stage_id: str
    title: str
    required: bool
    completion: str
    parent_ids: list[str] = Field(default_factory=list)
    instructions: str = ""
    attachments: list[DecAttachment] = Field(default_factory=list)
    order: int | None = None
    due: str = ""


class DecCondition(_FrozenModel):
    """规则单条件：``value`` 仅允许字符串或数字（拒绝布尔），``ref`` / ``source`` 可省略。"""

    join: str
    field: str
    op: str
    value: str | int | float
    ref: str | None = None
    source: str | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _reject_bool_value(cls, value: Any) -> Any:
        """布尔不是契约允许的条件值（Pydantic 默认会把 bool 当 int）。"""
        if isinstance(value, bool):
            raise ValueError("条件 value 仅允许字符串或数字")
        return value


class DecConditionGroup(_FrozenModel):
    """条件组：至少一条条件，``join`` 连接组内累计值与第 i 条条件。"""

    join: str
    conditions: list[DecCondition] = Field(min_length=1)


class DecRule(_FrozenModel):
    """启用规则：至少一个条件组；``groups[i].join`` 连接组间累计值与第 i 组结果。"""

    id: str
    version: int = 1
    action: str
    target_node_ids: list[str] = Field(default_factory=list)
    groups: list[DecConditionGroup] = Field(min_length=1)


class DecConfigSnapshot(_FrozenModel):
    """03 配置快照：``timezone`` / ``journeys`` / ``nodes`` / ``rules`` 均为必需键。"""

    timezone: str
    journeys: list[DecJourneyTemplate]
    nodes: list[DecNode]
    rules: list[DecRule]


class DecEmployee(_FrozenModel):
    """04 员工档案：除 ``department_path`` 外均可缺失，缺失事实按 D-22 判假。"""

    department_path: list[str] = Field(default_factory=list)
    position: str | None = None
    region: str | None = None
    entry_date: str | None = None
    employment_status: str | None = None
    account_status: str | None = None
    department_ids: list[str] | None = None


class DecJourneyInstance(_FrozenModel):
    """04 旅程实例：``template_id`` 对应 03 模板 ID。"""

    instance_id: str
    template_id: str


class DecTaskInstance(_FrozenModel):
    """04 任务实例：按实例与节点引用关联，``completed`` 是完成事实唯一来源。"""

    task_ref: str
    journey_instance_id: str
    node_id: str
    completed: bool


class DecDevice(_FrozenModel):
    """04 设备：``received_on`` 为空串或缺失按缺失处理。"""

    device_ref: str
    type: str
    status: str
    issued_on: str | None = None
    received_on: str | None = None


class DecFacts(_FrozenModel):
    """04 事实快照：顶层字段必需；``as_of`` 无时区时按 Asia/Shanghai 补齐。"""

    config_version: str
    facts_ref: str
    cycle_ref: str
    as_of: datetime
    employee: DecEmployee
    journeys: list[DecJourneyInstance]
    tasks: list[DecTaskInstance]
    devices: list[DecDevice] = Field(default_factory=list)

    @field_validator("as_of", mode="after")
    @classmethod
    def _attach_shanghai_tz(cls, value: datetime) -> datetime:
        """无时区的 ``as_of`` 按业务时区 Asia/Shanghai（+08:00）补齐。"""
        if value.tzinfo is None:
            return value.replace(tzinfo=SHANGHAI_TZ)
        return value


@dataclass(frozen=True)
class JourneyState:
    """旅程状态视图：响应体 ``journeys[]`` 的领域形状。"""

    journey_instance_id: str
    current_stage_ids: list[str]
    completed: bool
    reason: str


@dataclass(frozen=True)
class CardAction:
    """卡片动作：``code`` 仅 COMPLETE_TASK / CONFIRM_RECEIPT，``label`` 固定中文。"""

    code: str
    label: str


@dataclass(frozen=True)
class TaskCard:
    """任务卡：响应体 ``cards[]`` 的领域形状，``description`` 承载节点 instructions。"""

    type: str
    journey_instance_id: str
    stage_id: str
    node_id: str
    task_ref: str
    title: str
    description: str
    reason: str
    matched_rule_ids: list[str]
    actions: list[CardAction]


@dataclass(frozen=True)
class DecDecision:
    """确定性判定结果：旅程状态、卡片与等待原因短语（票 02 的 gaps 恒为空）。"""

    journeys: list[JourneyState]
    cards: list[TaskCard]
    gaps: list[str] = dc_field(default_factory=list)


class DecDecisionError(Exception):
    """预测依赖回查失败的领域异常基类（由契约适配层翻译成预测错误码）。"""


class DecConfigNotFoundError(DecDecisionError):
    """03 配置版本不存在（业务码 404 → ``CONFIG_NOT_FOUND``）。"""


class DecFactsExpiredError(DecDecisionError):
    """04 事实快照过期或不存在（业务码 410 → ``FACTS_EXPIRED``）。"""


class DecVersionMismatchError(DecDecisionError):
    """04 事实的 ``config_version`` 与请求配置版本不一致（→ ``VERSION_MISMATCH``）。"""


class DecEventIdentityConflictError(DecDecisionError):
    """02 回放时 04 的 ``cycle_ref`` 与首次回执不一致（→ ``IDEMPOTENCY_CONFLICT``）。"""


class DecServiceUnavailableError(DecDecisionError):
    """其余依赖失败、结构非法或预算耗尽（→ ``SERVICE_UNAVAILABLE``）。"""
