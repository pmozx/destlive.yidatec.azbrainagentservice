"""#10 会话详情：单次读会话 + 历史按落库快照原样返回（不重判知识版本/授权）。

不连库：把授权、会话 / 消息读取换成假对象，验两条外部行为——

1. 会话记录一次详情请求只读一次（调用方已读到的会话传给历史复用）；
2. 历史消息按落库快照原样返回，不再因知识版本切换/停用/删权重判隐藏。
"""

import types

import pytest

from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.service import KbChatService
from app.modules.kb.retrieval.service import KbRetrievalService

TENANT = "tenant-1"
USER_ID = 7


def _row(deps: list[dict[str, str]]) -> types.SimpleNamespace:
    """一条消息行的最小替身：只给 to_record 用到的字段。"""
    return types.SimpleNamespace(
        uuid="m-1",
        session_id="s",
        role="assistant",
        content="答案正文",
        citations=[],
        knowledge_deps=deps,
        status="active",
        created_time=None,
    )


async def test_history_returns_snapshot_without_rechecking_knowledge(monkeypatch: pytest.MonkeyPatch) -> None:
    """历史消息按落库快照原样展示：不再调用知识授权，也不因旧版本依赖判隐藏。"""

    async def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("历史快照不应再按知识授权或版本重判")

    monkeypatch.setattr(KbRetrievalService, "authorize_publications", boom)

    async def fake_list_visible(self, *, session_id: str, offset: int, limit: int):  # noqa: ANN001, ANN202
        return [_row([{"publication_id": "pub-old", "record_id": "rec-old"}])]

    monkeypatch.setattr(chat_service.KbChatMessageCRUD, "list_visible", fake_list_visible)

    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)
    page = await service.history(session_id="s", cursor=None, limit=10, session=object())
    assert len(page.items) == 1
    assert page.items[0].content_visible is True
    assert page.items[0].reason is None


async def test_history_reads_session_once_when_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """传了已读到的会话：历史不再二次读会话；没传时才按归属读一次。"""
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)
    reads: list[str] = []

    async def fake_get_owned(self, *, session_id: str, user_id: int):  # noqa: ANN001
        reads.append(session_id)
        return _row([])

    async def fake_list_visible(self, *, session_id: str, offset: int, limit: int):  # noqa: ANN001
        return [_row([])]

    monkeypatch.setattr(chat_service.KbChatSessionCRUD, "get_owned", fake_get_owned)
    monkeypatch.setattr(chat_service.KbChatMessageCRUD, "list_visible", fake_list_visible)

    page = await service.history(session_id="s", cursor=None, limit=10, session=object())
    assert reads == [], "已传会话记录 → 会话不被二次读取"
    assert len(page.items) == 1 and page.items[0].content_visible is True

    await service.history(session_id="s", cursor=None, limit=10)
    assert reads == ["s"], "未传时才读一次会话确认归属"
