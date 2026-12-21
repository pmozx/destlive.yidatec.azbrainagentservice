"""`/v3/dec` 契约请求与响应模型：01 对话决策与 02 事件决策入参校验、响应形状与字符串错误体。

口径（接口契约 01 / 02 / 设计 §5.7）：

1. 请求体**禁止多余字段**；`config_version` 为 64 位小写十六进制、`facts_ref` 为 UUID；
2. `request_id` 与 `event.id` 去空白非空且不超过 128 位，**不改写原值**（幂等键与回显都吃原值）；
3. `type` 只接受整数 `1` / `2`（显式拒绝布尔）；`scene` 仅 `HOME` / `CHAT`；
   `CHAT` 场景的消息不能为空白，但正文原样保留不 strip；
4. `selected_task_ref` / `shortcut_id` 的**空串按未提供**（None）处理，非空字符串原样保留；
5. 02 `event.type` 仅五个契约枚举；`event.occurred_at` 必须为带显式偏移的 ISO 8601，
   解析后规范化为 `+08:00` 参与事件身份摘要与回执元信息；`event.subject_ref` 缺失 / `null` / 空串
   统一归一为 `""`，非空原样保留不设长度限制；
6. 成功响应为裸 JSON（无 `code/msg/data` 外壳）；02 在 01 形状上增加 `event_id`；
   错误响应只有 `request_id`（取不到时省略）与字符串 `error` 两键。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.predict.dec.schema import SHANGHAI_TZ

#: `request_id` 最大长度（与 X-Request-Id 契约一致）
REQUEST_ID_MAX_LENGTH = 128
#: 02 `event.id` 最大长度（幂等键列宽同上限）
EVENT_ID_MAX_LENGTH = 128
#: 请求编号请求头名；必须携带且与正文 `request_id` 一致
REQUEST_ID_HEADER = "X-Request-Id"

_CONFIG_VERSION_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_FACTS_REF_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def normalize_occurred_at(value: str) -> str:
    """解析带显式偏移的 ISO 8601 时间并规范化成 `+08:00` 字符串。

    Args:
        value: 请求里的 `event.occurred_at` 原文。

    Returns:
        str: 转换到 `+08:00` 时区后的 ISO 8601 字符串，用于身份摘要与回执元信息。

    Raises:
        ValueError: 非 ISO 8601、纯日期或未携带显式时区偏移时抛出。
    """
    if "T" not in value.upper():
        raise ValueError("occurred_at 必须为带显式偏移的 ISO 8601 时间")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("occurred_at 必须为带显式偏移的 ISO 8601 时间") from exc
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        raise ValueError("occurred_at 必须带显式时区偏移")
    return parsed.astimezone(SHANGHAI_TZ).isoformat()


class _DecBaseRequest(BaseModel):
    """`/v3/dec` 请求公共字段：严格拒绝多余字段，校验请求编号、配置版本与事实引用。"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(description="幂等请求编号；去空白非空且不超过 128 位，与 `X-Request-Id` 一致")
    config_version: str = Field(description="配置版本，64 位小写十六进制")
    facts_ref: str = Field(description="事实快照引用，标准 UUID")

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        """请求编号去空白非空且长度不超过 128（原值不改写）。"""
        if not value.strip() or len(value) > REQUEST_ID_MAX_LENGTH:
            raise ValueError("request_id 不能为空白且长度不得超过 128")
        return value

    @field_validator("config_version")
    @classmethod
    def _validate_config_version(cls, value: str) -> str:
        """配置版本必须是 64 位小写十六进制字符串。"""
        if not _CONFIG_VERSION_PATTERN.fullmatch(value):
            raise ValueError("config_version 必须为 64 位小写十六进制")
        return value

    @field_validator("facts_ref")
    @classmethod
    def _validate_facts_ref(cls, value: str) -> str:
        """事实引用必须是标准 UUID 字符串。"""
        if not _FACTS_REF_PATTERN.fullmatch(value):
            raise ValueError("facts_ref 必须为 UUID")
        return value


class DecChatRequest(_DecBaseRequest):
    """`POST /v3/dec/chat` 请求体：严格拒绝多余字段。"""

    type: int = Field(description="决策类型：1 对话决策、2 外部机器人快捷入口")
    scene: Literal["HOME", "CHAT"] = Field(description="视角场景：HOME 首页、CHAT 对话")
    message: str = Field(description="员工消息原文；CHAT 场景不可为空白")
    selected_task_ref: str | None = Field(
        default=None,
        description="CHAT 卡片追问的任务引用；空串按未提供处理，HOME 场景忽略",
    )
    shortcut_id: str | None = Field(
        default=None,
        description="type=2 外部机器人快捷入口编号；空串按未提供处理，type=1 忽略",
    )

    @field_validator("type", mode="before")
    @classmethod
    def _validate_type(cls, value: Any) -> Any:
        """类型只接受整数 1 或 2（布尔不是整数语义，显式拒绝）。"""
        if isinstance(value, bool) or not isinstance(value, int) or value not in (1, 2):
            raise ValueError("type 仅允许整数 1 或 2")
        return value

    @field_validator("selected_task_ref", "shortcut_id", mode="before")
    @classmethod
    def _normalize_optional_text(cls, value: Any) -> Any:
        """可选字符串的空串按未提供（None）处理；其它值原样保留交由类型校验。"""
        if value == "":
            return None
        return value

    @model_validator(mode="after")
    def _require_chat_message(self) -> DecChatRequest:
        """CHAT 场景的消息不能为空白；正文不 strip。"""
        if self.scene == "CHAT" and not self.message.strip():
            raise ValueError("CHAT 场景的 message 不能为空白")
        return self


class DecEventDetail(BaseModel):
    """02 事件体：严格拒绝多余字段，发生时间规范化 `+08:00`，主体引用缺失/空串归一为 `""`。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="事件编号；幂等键，去空白非空且不超过 128 位，不改写原值")
    type: Literal[
        "TASK_COMPLETED",
        "DEVICE_CHANGED",
        "CONFIG_CHANGED",
        "EMPLOYEE_FACT_CHANGED",
        "TIME_TICK",
    ] = Field(description="事件类型，仅契约枚举五值")
    occurred_at: str = Field(description="事件发生时间；必须为带显式偏移的 ISO 8601，规范化为 `+08:00`")
    subject_ref: str = Field(
        default="",
        description="已知变更对象引用；缺失 / null / 空串归一为 `\"\"`，非空原样保留不设长度限制",
    )

    @field_validator("id")
    @classmethod
    def _validate_event_id(cls, value: str) -> str:
        """事件编号去空白非空且长度不超过 128（原值不改写）。"""
        if not value.strip() or len(value) > EVENT_ID_MAX_LENGTH:
            raise ValueError("event.id 不能为空白且长度不得超过 128")
        return value

    @field_validator("occurred_at")
    @classmethod
    def _validate_occurred_at(cls, value: str) -> str:
        """发生时间必须是带显式偏移的 ISO 8601 并规范化为 `+08:00`。"""
        return normalize_occurred_at(value)

    @field_validator("subject_ref", mode="before")
    @classmethod
    def _normalize_subject_ref(cls, value: Any) -> Any:
        """主体引用缺失 / null / 空串统一归一为 `""`；非空字符串原样保留。"""
        if value is None or value == "":
            return ""
        return value


class DecEventRequest(_DecBaseRequest):
    """`POST /v3/dec/events` 请求体：01 公共字段加 `event` 嵌套对象，严格拒绝多余字段。"""

    event: DecEventDetail = Field(description="员工事实变更事件")


def event_identity_projection(event: DecEventDetail) -> dict[str, str]:
    """02 事件身份投影：事件编号、类型、归一主体与规范化发生时间。

    投影不含 `request_id`、`config_version` 与 `facts_ref`，这样版本漂移可落
    `VERSION_MISMATCH`、回放可替换请求引用。

    Args:
        event: 已通过校验的事件体。

    Returns:
        dict[str, str]: 参与幂等摘要与回执身份元信息的事件身份四元组。
    """
    return {
        "event_id": event.id,
        "event_type": event.type,
        "subject_ref": event.subject_ref,
        "occurred_at": event.occurred_at,
    }



class DecJourneyState(BaseModel):
    """旅程状态视图：响应体 `journeys[]` 的元素。"""

    journey_instance_id: str
    current_stage_ids: list[str]
    completed: bool
    reason: str


class DecCardAction(BaseModel):
    """卡片动作：`code` 为稳定动作码，`label` 为固定中文文案。"""

    code: str
    label: str


class DecTaskCard(BaseModel):
    """任务卡：响应体 `cards[]` 的元素。"""

    type: Literal["TASK"] = "TASK"
    journey_instance_id: str
    stage_id: str
    node_id: str
    task_ref: str
    title: str
    description: str
    reason: str
    matched_rule_ids: list[str]
    actions: list[DecCardAction]


class DecChatResponse(BaseModel):
    """`POST /v3/dec/chat` 成功响应：裸 JSON，无 `code/msg/data` 外壳。"""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "request_id": "req-home-1",
                "config_version": "0" * 64,
                "facts_ref": "00000000-0000-4000-8000-000000000017",
                "journeys": [
                    {
                        "journey_instance_id": "ji1",
                        "current_stage_ids": ["d1"],
                        "completed": False,
                        "reason": "入职首日必需任务尚未完成。",
                    }
                ],
                "answer": "今天可以先办理：首次触达用户、Authenticator 配置。",
                "cards": [
                    {
                        "type": "TASK",
                        "journey_instance_id": "ji1",
                        "stage_id": "d1",
                        "node_id": "mfa",
                        "task_ref": "t2",
                        "title": "Authenticator 配置",
                        "description": "按指引绑定 K 账号。",
                        "reason": "已满足办理条件",
                        "matched_rule_ids": ["account"],
                        "actions": [{"code": "COMPLETE_TASK", "label": "确认完成"}],
                    }
                ],
            }
        }
    )

    request_id: str
    config_version: str
    facts_ref: str
    journeys: list[DecJourneyState]
    answer: str
    cards: list[DecTaskCard]


class DecEventResponse(DecChatResponse):
    """`POST /v3/dec/events` 成功响应：01 形状加回显 `event_id`。"""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "request_id": "req-ev-1",
                "config_version": "0" * 64,
                "facts_ref": "00000000-0000-4000-8000-000000000019",
                "journeys": [
                    {
                        "journey_instance_id": "ji1",
                        "current_stage_ids": ["w1"],
                        "completed": False,
                        "reason": "第一周必需任务尚未完成。",
                    }
                ],
                "answer": "推荐任务已更新：常用 IT 工具介绍、iPad 签收。",
                "cards": [],
                "event_id": "ev-1",
            }
        }
    )

    event_id: str


class DecErrorResponse(BaseModel):
    """`/v3` 字符串错误体：`request_id` 能识别时回显、否则省略；`error` 为稳定错误码。"""

    request_id: str | None = None
    error: str


#: `/v3/dec` 的公共错误响应声明：与 `/v1` 的裸 `{"error": {...}}` 不同，是两键字符串错误体
DEC_COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": DecErrorResponse, "description": "参数校验失败（`INVALID_REQUEST`）"},
    401: {
        "model": DecErrorResponse,
        "description": "签名缺失 / 不符 / 时间戳越窗 / nonce 重放（`INVALID_SIGNATURE`），带 `WWW-Authenticate`",
    },
    404: {"model": DecErrorResponse, "description": "配置版本不存在（`CONFIG_NOT_FOUND`）"},
    409: {
        "model": DecErrorResponse,
        "description": "版本不一致（`VERSION_MISMATCH`）/ 幂等异正文或处理中（`IDEMPOTENCY_CONFLICT`）",
    },
    410: {"model": DecErrorResponse, "description": "事实快照已过期或不存在（`FACTS_EXPIRED`）"},
    # FastAPI 有请求体时默认会记一笔 422。本组路由已把参数校验归一成 400，
    # 这里占位改写描述，避免联调方按 422 写错误分支。
    422: {
        "model": DecErrorResponse,
        "description": "本组**不会返回 422**：参数校验失败已归一为 400 `INVALID_REQUEST`（本条仅用于抑制默认说明）",
    },
    503: {
        "model": DecErrorResponse,
        "description": "依赖服务暂不可用（`SERVICE_UNAVAILABLE`）/ 外部机器人尚未开通（`SHORTCUT_UNAVAILABLE`）",
    },
}


#: 02 事件决策的公共错误响应：与 01 同形，但 503 仅 `SERVICE_UNAVAILABLE`（不出现 `SHORTCUT_UNAVAILABLE`）
DEC_EVENT_COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    **DEC_COMMON_RESPONSES,
    503: {
        "model": DecErrorResponse,
        "description": "依赖服务暂不可用（`SERVICE_UNAVAILABLE`）",
    },
}
