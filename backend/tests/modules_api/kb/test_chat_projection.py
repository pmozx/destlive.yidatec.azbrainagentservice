"""#15 出参投影：``result`` 四结构与 ``operation`` 的对应关系由模型钉住。

手册把 ``result`` 写成 oneOf，且明确「不是永远返回 Chat 答案」：#13 清空也记
``mutation``，所以 ``operation`` 单独定不了形状。这里钉住三件事：

1. 四种结构（生成 / 会话 / 删除 / 清空）都能落在对应 ``operation`` 下；
2. 拿错结构（例如 ``delete`` 配会话回执）当场报错，而不是发给调用方自己猜；
3. 条件字段按 ``exclude_none`` 整键消失，而 ``result_visible=false`` 这种显式值必须保留。
"""

import pytest
from pydantic import ValidationError

from app.modules_api.kb.chat.schema import (
    OPERATION_COMPLETION,
    OPERATION_DELETE,
    OPERATION_MUTATION,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    ChatRequestResultResponse,
)

_CITATION = {
    "index": 1,
    "citation_id": "c1",
    "resource_type": "document",
    "resource_id": "doc-001",
    "publication_id": "pub-001",
    "record_id": "record-001",
    "version_id": "1",
    "revision": 101,
    "chunk_id": "record-001:1",
    "quote": "在服务台提交 VPN 申请。",
}

_COMPLETION = {
    "request_id": "request-original-001",
    "session_id": "ai-session-001",
    "user_message_id": "ai-user-001",
    "assistant_message_id": "ai-assistant-001",
    "status": "completed",
    "answer": "请在服务台提交 VPN 申请。[1]",
    "citations": [_CITATION],
    "source_snapshots": [
        {
            "resource_type": "document",
            "resource_id": "doc-001",
            "publication_id": "pub-001",
            "record_id": "record-001",
            "version_id": "1",
            "revision": 101,
        }
    ],
    "authorization_scope_id": "scope-001",
    "no_evidence": False,
    "finish_reason": "stop",
}

_SESSION = {
    "request_id": "request-original-002",
    "session_id": "ai-session-001",
    "title": "新对话",
    "created_at": "2026-11-20T02:00:00Z",
    "updated_at": "2026-11-20T02:00:00Z",
}

_DELETE = {
    "request_id": "request-original-003",
    "session_id": "ai-session-001",
    "deleted": True,
}
_CLEAR = {
    "request_id": "request-original-004",
    "session_id": "ai-session-001",
    "cleared": True,
}


def _response(
    operation: str, result: dict[str, object] | None = None
) -> ChatRequestResultResponse:
    """按 #15 的可见分支构造响应：``status=completed`` + ``result_visible=true``。"""
    return ChatRequestResultResponse(
        request_id="query-001",
        operation=operation,
        status=STATUS_COMPLETED,
        result_visible=result is not None,
        result=result,
    )


@pytest.mark.parametrize(
    ("operation", "result", "expected"),
    [
        (OPERATION_COMPLETION, _COMPLETION, "ChatCompletionResponse"),
        (OPERATION_MUTATION, _SESSION, "ChatSessionPayload"),
        (OPERATION_MUTATION, _CLEAR, "ChatSessionClearReceipt"),
        (OPERATION_DELETE, _DELETE, "ChatSessionDeleteReceipt"),
    ],
)
def test_result_structure_matches_operation(
    operation: str, result: dict[str, object], expected: str
) -> None:
    """四种结构各自落在允许的 ``operation`` 下，结构类型由必填字段决定。

    Args:
        operation: 台账口径的原操作类别。
        result: 原操作回执的投影。
        expected: 期望落成的响应模型名。
    """
    assert type(_response(operation, result).result).__name__ == expected


@pytest.mark.parametrize(
    ("operation", "result"),
    [
        (OPERATION_DELETE, _SESSION),
        (OPERATION_DELETE, _COMPLETION),
        (OPERATION_COMPLETION, _SESSION),
        (OPERATION_MUTATION, _DELETE),
    ],
)
def test_operation_and_result_must_agree(
    operation: str, result: dict[str, object]
) -> None:
    """拿错结构当场报错：``delete`` 不能会话回执，``completion`` 不能会话回执。

    Args:
        operation: 台账口径的原操作类别。
        result: 与该 operation 不匹配的结构。
    """
    with pytest.raises(ValidationError):
        _response(operation, result)


def test_result_only_when_completed_and_visible() -> None:
    """``result`` 只在 ``completed`` 时可返回；``pending`` 带 result 属于分支写错。"""
    with pytest.raises(ValidationError):
        ChatRequestResultResponse(
            request_id="query-002",
            operation=OPERATION_COMPLETION,
            status=STATUS_PENDING,
            result_visible=True,
            result=_COMPLETION,
        )


def test_reason_excludes_result() -> None:
    """``reason`` 只描述「结果不可展示」，不能与 ``result`` 并列。"""
    with pytest.raises(ValidationError):
        ChatRequestResultResponse(
            request_id="query-003",
            operation=OPERATION_COMPLETION,
            status=STATUS_COMPLETED,
            result_visible=True,
            result=_COMPLETION,
            reason="SOURCE_UNAVAILABLE",
        )


def test_conditional_keys_omitted_from_pending_branch() -> None:
    """``pending`` 分支序列化后只剩四个键：条件字段整键消失，而不是补 ``null``。"""
    dumped = ChatRequestResultResponse(
        request_id="query-004",
        operation=OPERATION_COMPLETION,
        status=STATUS_PENDING,
        result_visible=False,
    ).model_dump(mode="json", exclude_none=True)
    assert dumped == {
        "request_id": "query-004",
        "operation": OPERATION_COMPLETION,
        "status": STATUS_PENDING,
        "result_visible": False,
    }


def test_failed_branch_carries_error_only() -> None:
    """失败分支只带 ``error``；取消分支保持 ``result_visible=false`` 且没有结果。"""
    failed = ChatRequestResultResponse(
        request_id="query-005",
        operation=OPERATION_COMPLETION,
        status=STATUS_FAILED,
        error={"code": "INTERNAL_ERROR", "message": "内部错误。", "retryable": False},
    ).model_dump(mode="json", exclude_none=True)
    assert set(failed) == {"request_id", "operation", "status", "error"}

    cancelled = ChatRequestResultResponse(
        request_id="query-006",
        operation=OPERATION_MUTATION,
        status=STATUS_CANCELLED,
        result_visible=False,
    ).model_dump(mode="json", exclude_none=True)
    assert "reason" not in cancelled and "result" not in cancelled
