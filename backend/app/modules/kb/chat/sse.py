"""AI 对话 SSE 帧口径：事件名、错误码与 payload 构造函数。

三条约束直接落在本模块：

1. **事件名封闭**：只有 ``meta`` / ``stage`` / ``ping`` / ``delta`` / ``citations`` / ``done`` / ``error``
   七个，编排层只从这里取构造函数，不在 `service.py` 里手拼字典；
2. **帧是传输层的事**：本模块只产出 ``{"event": str, "data": dict}``，``delta`` 帧另带 ``id``
   （值即 ``seq``，序列化后成为 SSE ``id:`` 行），序列化在 ``app/utils/sse.format_sse``，
   改帧格式不必动编排逻辑；
3. **错误码封闭**：``error`` 帧的 ``code`` 必须取自 ``ERR_*``；``retryable=True`` 的语义是
   「服务端确认一条消息都没写，调用方原样重试是安全的」。契约 #16 在契约层把这份封闭集合
   映射为契约错误码（``NOT_FOUND`` / ``INTERNAL_ERROR`` 等），映射不在本模块做。

``meta`` 必须是第一帧、``done``/``error`` 必须唯一且是最后一帧——顺序由
`service.completion_stream` 保证，本模块只负责字段形状。

协议 v2（``PROTOCOL_VERSION=2``）相对 v1 的增量：``meta`` 用 ``protocol_version`` 声明版本；
新增 ``stage(retrieved)`` 帧携带候选命中数；``delta`` 以 ``seq`` 作 SSE ``id``；
``done`` 的正文由调用方给出（管理端自己的字段 / 契约 #14 响应字段），本模块统一追加
``used_citation_indexes`` 与 ``protocol_version``。
"""

from collections.abc import Mapping, Sequence
from typing import Any

#: 协议版本：不兼容变更（删/改事件或字段语义）时必须升版，并在 meta 首帧声明
PROTOCOL_VERSION = 2

# ── 事件名 ──────────────────────────────────────────────────────────────────
EVENT_META = "meta"
EVENT_STAGE = "stage"
EVENT_PING = "ping"
EVENT_DELTA = "delta"
EVENT_CITATIONS = "citations"
EVENT_DONE = "done"
EVENT_ERROR = "error"

# ── stage.phase（只允许这三个阶段）────────────────────────────────────────────
PHASE_RETRIEVING = "retrieving"
#: 检索完成：只下候选命中数，不下完整引用（避免「先 8 条后 3 条」的闪现）
PHASE_RETRIEVED = "retrieved"
PHASE_GENERATING = "generating"

# ── 错误码（封闭枚举，与规范 §五 表格一一对应）─────────────────────────────────
ERR_INVALID_REQUEST = "INVALID_REQUEST"
ERR_SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
ERR_TURN_DISCARDED = "TURN_DISCARDED"
ERR_DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
ERR_MODEL_FAILED = "MODEL_FAILED"
ERR_TIMEOUT = "TIMEOUT"
ERR_INTERNAL = "INTERNAL"


def meta_event(*, session_id: str, request_id: str) -> dict[str, Any]:
    """首帧：协议版本 + 追踪 ID + 会话 ID（首轮自动建的会话也在此返回）。

    Args:
        session_id: 本轮落库的会话 ID。
        request_id: 调用方的请求 ID（管理端是服务端生成的追踪 ID）。
    """
    return {
        "event": EVENT_META,
        "data": {"protocol_version": PROTOCOL_VERSION, "request_id": request_id, "session_id": session_id},
    }


def stage_event(*, phase: str, elapsed_ms: int, hit_count: int | None = None) -> dict[str, Any]:
    """阶段帧：让前端在首字到达前有进度可显示（检索 / 检索完成 / 生成三段）。

    Args:
        phase: 取 ``PHASE_RETRIEVING`` / ``PHASE_RETRIEVED`` / ``PHASE_GENERATING``。
        elapsed_ms: 开流至今的耗时（毫秒）。
        hit_count: 仅 ``retrieved`` 阶段给：本轮候选命中条数；其余阶段省略该键。
    """
    data: dict[str, Any] = {"phase": phase, "elapsed_ms": elapsed_ms}
    if hit_count is not None:
        data["hit_count"] = hit_count
    return {"event": EVENT_STAGE, "data": data}


def ping_event(*, elapsed_ms: int) -> dict[str, Any]:
    """心跳帧：只保活，不含业务字段（网关空闲断连阈值常在 30–60s）。

    Args:
        elapsed_ms: 开流至今的耗时（毫秒）。
    """
    return {"event": EVENT_PING, "data": {"elapsed_ms": elapsed_ms}}


def delta_event(*, seq: int, text: str) -> dict[str, Any]:
    """增量帧：``seq`` 从 1 连续递增，同时作为 SSE ``id`` 便于定位丢帧。

    Args:
        seq: 本片序号（从 1 开始）。
        text: 本片正文增量。
    """
    return {"event": EVENT_DELTA, "id": str(seq), "data": {"seq": seq, "text": text}}


def citations_event(*, citations: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """引用帧：元素为展示条目（编号/标题/摘要/页码/预览地址），证据不足时为空数组。

    落库的引用是「契约八元组 + 展示字段」的超集；发给前端前由
    ``schema.display_citation`` 收窄，内部文档与切片主键不出现在帧里。

    Args:
        citations: 已收窄的展示条目序列；无引用时传空序列。
    """
    return {"event": EVENT_CITATIONS, "data": {"citations": list(citations)}}


def done_event(*, payload: Mapping[str, Any], used_citation_indexes: Sequence[int]) -> dict[str, Any]:
    """收尾帧：``payload`` 是调用方给出的终稿正文，本模块只追加协议字段。

    ``payload`` 的形状由出口决定：契约 #16 传 #14 响应字段（含落库终稿与引用八元组），
    管理端传页面所需的字段（含 ``elapsed_ms``）。客户端必须以 ``answer`` 覆盖流式期间
    渲染的文本。

    Args:
        payload: 终稿正文（必须含 ``answer`` 等本轮字段）。
        used_citation_indexes: 清洗后正文里实际引用的编号（升序）；拒答时为空序列。
    """
    data = dict(payload)
    data["used_citation_indexes"] = list(used_citation_indexes)
    data["protocol_version"] = PROTOCOL_VERSION
    return {"event": EVENT_DONE, "data": data}


def error_event(
    *,
    code: str,
    message: str,
    retryable: bool,
    session_id: str | None = None,
) -> dict[str, Any]:
    """错误帧：``message`` 面向使用者，堆栈与内部地址只进日志。

    Args:
        code: 协议错误码，必须取自 ``ERR_*``（契约 #16 在契约层再映射为契约码）。
        message: 面向使用者的说明。
        retryable: 服务端是否确认一条消息都没写（true 时原样重试安全）。
        session_id: 能确定会话时回带，便于页面定位。
    """
    return {
        "event": EVENT_ERROR,
        "data": {"code": code, "message": message, "retryable": retryable, "session_id": session_id},
    }
