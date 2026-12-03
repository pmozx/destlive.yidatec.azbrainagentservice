"""检索链路每次请求只求值一次授权（ticket 04 · Part B）。

「同一请求内授权只求值一次，检索与可见性共用结果」的两条支撑：

1. 可见性一侧：``authorize_publications``（收窄）与 ``list_authorized_publication_ids``（全量）
   共用 :meth:`SbpKmDocPublicationService._visible_authorized_ids` 单一实现，规则解析在单请求
   内记忆化、不跨请求缓存——已由 ``tests/modules/gsi/test_gsi_authorize_scope.py`` 覆盖；
2. 检索一侧：本文件验证 ``natural_language_search`` / ``keyword_search`` 各自只调用一次授权，
   不在召回链路上重复求值。授权集合为空时短路返回，连向量化 / 候选查询都不发起。

不连库：把 ``authorized_publication_ids`` 换成计数桩，会话工厂与检索仓储换成假对象，
只验编排层对授权的求值次数与短路语义。
"""

from typing import Any

import pytest

from app.modules.kb.retrieval import service as retrieval_service
from app.modules.kb.retrieval.schema import SearchQuery


class _FakeSession:
    """假会话：只满足 ``async with`` 协议，检索仓储已被整体替换，不会真正用它查库。"""

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeCrud:
    """候选查询桩：向量 / 关键词通道都返回空，让链路在授权之后立即收敛为空结果。"""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def vector_candidates(self, **_kwargs: Any) -> list[Any]:
        return []

    async def keyword_candidates(self, **_kwargs: Any) -> list[Any]:
        return []


def _wire_once_counter(monkeypatch: pytest.MonkeyPatch, authorized: set[str]) -> list[str]:
    """把授权桩成计数器，并替掉会话工厂 / 仓储 / 向量化，返回记录调用次数的列表。"""
    calls: list[str] = []

    async def _counting(self: retrieval_service.KbRetrievalService, user_id: str) -> set[str]:
        calls.append(user_id)
        return set(authorized)

    async def _fake_embed(_query: str) -> list[float]:
        return [0.0]

    monkeypatch.setattr(retrieval_service.KbRetrievalService, "authorized_publication_ids", _counting)
    monkeypatch.setattr(retrieval_service.KbRetrievalService, "_embed_query", staticmethod(_fake_embed))
    monkeypatch.setattr(retrieval_service, "async_session_factory", lambda: _FakeSession())
    monkeypatch.setattr(retrieval_service, "KbSearchCRUD", _FakeCrud)
    return calls


def _query(mode_user: str = "900001") -> SearchQuery:
    return SearchQuery(query="怎么办理 vpn", tenant_id="gsi-default", user_id=mode_user, limit=5)


async def test_natural_language_search_authorizes_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """自然语言通道：一次检索只求值一次授权，即便后面还有双通道召回与精排。"""
    calls = _wire_once_counter(monkeypatch, authorized={"pub-a"})

    await retrieval_service.KbRetrievalService().natural_language_search(_query())

    assert calls == ["900001"], "检索链路只有一个授权入口"


async def test_natural_language_search_short_circuits_without_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """授权集合为空：一次求值后直接返回空结果，不再向量化 / 查候选。"""
    calls = _wire_once_counter(monkeypatch, authorized=set())
    embed_calls: list[str] = []

    async def _counting_embed(_query: str) -> list[float]:
        embed_calls.append("embed")
        return [0.0]

    monkeypatch.setattr(retrieval_service.KbRetrievalService, "_embed_query", staticmethod(_counting_embed))

    result = await retrieval_service.KbRetrievalService().natural_language_search(_query())

    assert calls == ["900001"]
    assert embed_calls == [], "无授权即空结果，不该再打向量化"
    assert result.hits == ()


async def test_keyword_search_authorizes_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """关键词通道同样只调用一次授权。"""
    calls = _wire_once_counter(monkeypatch, authorized={"pub-a"})

    await retrieval_service.KbRetrievalService().keyword_search(_query())

    assert calls == ["900001"], "关键词检索只有一个授权入口"
