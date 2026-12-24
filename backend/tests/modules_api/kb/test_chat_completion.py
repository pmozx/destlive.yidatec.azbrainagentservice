"""#14 生成入口的前置判断：非流式承诺，以及已废弃的 ``model_key``。

``model_key`` 由 AI 侧统一维护模型配置（ADR-0009）：字段与必填校验照旧，取值不参与选型。
这里钉住「非 default 值不再 400」，防止旧的白名单拒绝被加回来。领域服务换成「会话不存在」
的替身，用来证明前置判断已经放过、请求走到了归属校验这一步。
"""

import pytest

from app.core.exceptions import CustomException
from app.modules.kb.chat_session.service import ChatSessionNotFoundError
from app.modules_api.base.errors import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    NOT_FOUND,
    UNSUPPORTED_STREAM,
    ContractApiError,
)
from app.modules_api.kb.chat import service as chat_api
from app.modules_api.kb.chat.schema import ChatCompletionRequest


def _payload(*, model_key: str = "default", stream: bool = False) -> ChatCompletionRequest:
    """一份能通过 Schema 校验的 #14 正文；用例只改本文件关心的两个字段。"""
    return ChatCompletionRequest.model_validate(
        {
            "request_id": "req-001",
            "tenant_id": "gsi-default",
            "user_id": "42",
            "session_id": "ai-session-001",
            "question": "如何申请 VPN？",
            "prompt_text": "仅依据本轮证据回答。",
            "model_key": model_key,
            "stream": stream,
            "authorization": {
                "scope_id": "scope-001",
                "issued_at": 1_800_000_000_000,
                "expires_at": 1_800_000_060_000,
            },
            "options": {"language": "zh-CN", "max_output_tokens": 512},
        }
    )


class _Ledger:
    """台账替身：只记调用顺序，不落库。"""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[str] = []

    async def start(self, *, request_id: str, operation: str) -> None:
        """记下开单。"""
        self.started.append(request_id)

    async def finish(self, *, request_id: str, status: str, error_code: str | None = None) -> None:
        """记下收尾时的错误码。"""
        self.finished.append(error_code or status)


class _NoSessionService:
    """领域服务替身：走到这里就说明前置判断已经放过，然后按「会话不存在」失败。"""

    def __init__(self, *, user_id: int, tenant_id: str) -> None:
        self.user_id = user_id

    async def completion(self, **kwargs: object) -> None:
        """一律当作会话不存在：本文件不验生成编排。"""
        raise ChatSessionNotFoundError("会话不存在")


class _LeakyGenerationService:
    """模型装配/调用失败替身：原异常带内部模型键与 max_tokens，不能透给 #14 调用方。"""

    def __init__(self, *, user_id: int, tenant_id: str) -> None:
        self.user_id = user_id

    async def completion(self, **kwargs: object) -> None:
        """抛带内部细节的基座业务异常。"""
        raise CustomException(
            msg="模型 deepseek-v4-flash 不可用（装配期初始化失败）：max_tokens=4096",
            status_code=503,
        )


async def test_completion_rejects_stream_before_anything_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """``stream=true`` 在进入检索与模型调用之前拒绝：契约本期只支持非流式。"""
    ledger = _Ledger()
    monkeypatch.setattr(chat_api, "_LEDGER", ledger)

    with pytest.raises(ContractApiError) as exc_info:
        await chat_api.create_completion(_payload(stream=True))

    assert exc_info.value.code == UNSUPPORTED_STREAM
    assert ledger.started == [], "拒绝必须发生在开台账之前"


async def test_completion_accepts_deprecated_model_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 default 的 ``model_key`` 不再 400：字段已废弃，模型只由配置表决定。"""
    ledger = _Ledger()
    monkeypatch.setattr(chat_api, "_LEDGER", ledger)
    monkeypatch.setattr(chat_api, "KbChatService", _NoSessionService)

    with pytest.raises(ContractApiError) as exc_info:
        await chat_api.create_completion(_payload(model_key="gpt-4o-legacy"))

    assert exc_info.value.code == NOT_FOUND, "请求越过前置判断后按会话归属报 404"
    assert exc_info.value.code != INVALID_REQUEST, "不能再按模型标识白名单拒绝"
    assert ledger.started == ["req-001"], "废弃字段不影响正常流程"
    assert ledger.finished == [NOT_FOUND], "失败也要给台账收尾"


async def test_completion_sanitizes_generation_failure_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """生成侧内部异常：台账记内部错误，对外只给通用文案，不透出模型键与参数。"""
    ledger = _Ledger()
    monkeypatch.setattr(chat_api, "_LEDGER", ledger)
    monkeypatch.setattr(chat_api, "KbChatService", _LeakyGenerationService)

    with pytest.raises(ContractApiError) as exc_info:
        await chat_api.create_completion(_payload())

    error = exc_info.value
    assert error.code == INTERNAL_ERROR
    assert error.status_code == 500
    assert error.message == "问答生成暂不可用，请稍后重试。"
    assert "deepseek" not in error.message
    assert "max_tokens" not in error.message
    assert ledger.started == ["req-001"]
    assert ledger.finished == [INTERNAL_ERROR]
