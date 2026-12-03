"""#10 会话详情单次读会话 + 本页授权（ticket 03，编排层）。

不连库：把授权、发布单元指针、会话 / 消息读取都换成假对象，只验两条外部行为——

1. 会话记录一次详情请求只读一次（调用方已读到的会话传给历史复用）；
2. 可见性只对本页消息引用到的 publication 求值，且每条结论与改动前一致。
"""

import types

import pytest

from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.service import KbChatService
from app.modules.kb.retrieval.service import KbRetrievalService

TENANT = "tenant-1"
USER_ID = 7


def _row(deps: list[dict[str, str]]) -> types.SimpleNamespace:
    """一条消息行的最小替身：只给 to_record / 依赖收集用到的字段。"""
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


async def test_dependency_visibility_only_authorizes_page_publications(monkeypatch: pytest.MonkeyPatch) -> None:
    """可见性只为本页引用的发布单元求值；命中授权且指针一致才可见。"""
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)
    captured: dict[str, object] = {}

    async def fake_authorize(self: KbRetrievalService, user_id: str, publication_ids):  # noqa: ANN001
        captured["ids"] = set(publication_ids)
        return {"pub-1"}

    async def fake_pointers(self, ids):  # noqa: ANN001, ANN202
        return {pid: "rec-1" for pid in ids}

    monkeypatch.setattr(KbRetrievalService, "authorize_publications", fake_authorize)
    monkeypatch.setattr(chat_service.KbPublicationCRUD, "effective_pointers", fake_pointers)

    batches = [
        [{"publication_id": "pub-1", "record_id": "rec-1"}],
        [{"publication_id": "pub-2", "record_id": "rec-2"}],
    ]
    result = await service.dependency_visibility(batches)

    assert captured["ids"] == {"pub-1", "pub-2"}, "只按本页引用求值"
    assert result == [True, False], "pub-1 有效可见、pub-2 不在授权集合内不可见"


async def test_dependency_visibility_without_deps_skips_authz(monkeypatch: pytest.MonkeyPatch) -> None:
    """整批都没有知识依赖：直接全部可见，一次授权都不发起。"""
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    async def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("无知识依赖不应调用授权")

    monkeypatch.setattr(KbRetrievalService, "authorize_publications", boom)
    assert await service.dependency_visibility([[], []]) == [True, True]


async def test_history_reads_session_once_when_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """传了已读到的会话：历史不再二次读会话；没传时才按归属读一次。"""
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)
    reads: list[str] = []

    async def fake_get_owned(self, *, session_id: str, user_id: int):  # noqa: ANN001
        reads.append(session_id)
        return _row([])

    async def fake_list_visible(self, *, session_id: str, offset: int, limit: int):  # noqa: ANN001
        return [_row([])]

    async def fake_visibility(self, batches):  # noqa: ANN001, ANN202
        return [True] * len(batches)

    monkeypatch.setattr(chat_service.KbChatSessionCRUD, "get_owned", fake_get_owned)
    monkeypatch.setattr(chat_service.KbChatMessageCRUD, "list_visible", fake_list_visible)
    monkeypatch.setattr(KbChatService, "dependency_visibility", fake_visibility)

    page = await service.history(session_id="s", cursor=None, limit=10, session=object())
    assert reads == [], "已传会话记录 → 会话不被二次读取"
    assert len(page.items) == 1 and page.items[0].content_visible is True

    await service.history(session_id="s", cursor=None, limit=10)
    assert reads == ["s"], "未传时才读一次会话确认归属"
