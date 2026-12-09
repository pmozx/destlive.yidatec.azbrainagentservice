"""SSE（Server-Sent Events）帧工具：响应头常量与事件字典序列化。

链路层只产出 ``{"event": str, "data": dict}``，序列化在此收口；
改帧格式不必改动检索/生成逻辑。帧契约（事件名、顺序、错误码）由
``app.modules.kb.chat.sse`` 与 ``tests/support.parse_sse_frames`` 共同定义。
"""

import json

# SSE 响应头：禁用 Nginx 缓冲，否则全部帧会攒到流结束才一次性吐出；
# no-transform 阻止中间层改写/压缩分块（gzip 需要攒块，与逐帧推送直接冲突）
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
SSE_MEDIA_TYPE = "text/event-stream"


def format_sse(event: dict) -> str:
    """事件字典 → SSE 帧（可选 ``id:`` 行 + ``event:`` + 单行 ``data:`` + 空行结尾）。

    ``id`` 只在帧字典里带了键时输出（当前只有 ``delta`` 帧用 ``seq`` 当 ``id``）。
    ``data`` 只写一行：多行 ``data:`` 虽然 SSE 规范允许（拼接时插 ``\\n``），但会让 JSON
    解析依赖客户端实现细节；中文不转义，线上抓包可读且字节更少。

    Args:
        event: 帧字典，至少含 ``event`` 与 ``data``；``id`` 可选。

    Returns:
        str: 可直接写进响应体的一段 SSE 文本。
    """
    payload = json.dumps(event["data"], ensure_ascii=False, separators=(",", ":"))
    frame = f"id: {event['id']}\n" if event.get("id") is not None else ""
    return f"{frame}event: {event['event']}\ndata: {payload}\n\n"
