"""#10 本页授权（ticket 03）：授权收窄到给定集合 + 规则解析单请求内记忆化。

不连库：把 CRUD 换成假对象，只验 ``SbpKmDocPublicationService`` 这一层的三条口径——

1. ``authorize_publications`` 把候选收窄到本页引用的 publication（不枚举全库）；
2. 同一 ``snapshot_json`` 在**一次调用内**只解析一次（记忆化）；
3. 缓存不跨调用复用（下一个请求能看到规则变更）。

判定语义（团队键、有效规则、可见）与 :meth:`list_authorized_publication_ids` 完全一致。
"""

import pytest

from app.modules_gsi.km.doc_publication import service as gsi_service
from app.modules_gsi.km.doc_publication.schema import AuthorizedCandidate, EffectiveRule
from app.modules_gsi.km.doc_publication.service import SbpKmDocPublicationService

USER_ID = "42"
SNAP_OPEN = '{"invisibleTeams": []}'
SNAP_BLOCKED = '{"invisibleTeams": ["team-a"]}'


def _candidate(publication_id: str, snapshot: str, *, resource_type: str = "document") -> AuthorizedCandidate:
    return AuthorizedCandidate(
        publication_id=publication_id,
        doc_id=f"doc-{publication_id}",
        record_id=f"rec-{publication_id}",
        snapshot_json=snapshot,
        resource_type=resource_type,
    )


class _FakeCrud:
    """假仓储：按 publication_ids 过滤候选，并记录每次收到的收窄集合。"""

    def __init__(self, team_keys: set[str], candidates: list[AuthorizedCandidate]) -> None:
        self._teams = team_keys
        self._candidates = candidates
        self.narrowed: list[tuple[str, ...] | None] = []

    async def list_member_team_keys(self, *, user_id: int) -> set[str]:
        return set(self._teams)

    async def list_authorized_candidates(self, *, team_keys, publication_ids=None):  # noqa: ANN001, ANN202
        self.narrowed.append(None if publication_ids is None else tuple(sorted(publication_ids)))
        if publication_ids is None:
            return list(self._candidates)
        wanted = set(publication_ids)
        return [c for c in self._candidates if c.publication_id in wanted]


def _service(crud: _FakeCrud) -> SbpKmDocPublicationService:
    service = SbpKmDocPublicationService.__new__(SbpKmDocPublicationService)
    service.crud = crud
    return service


async def test_authorize_publications_only_evaluates_given_ids() -> None:
    """收窄：候选查询只带本页引用的 ID，结果也只可能是给定集合的子集。"""
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN), _candidate("p2", SNAP_OPEN), _candidate("p3", SNAP_OPEN)])
    service = _service(crud)

    visible = await service.authorize_publications(USER_ID, ["p1", "p3"])

    assert crud.narrowed == [("p1", "p3")], "只按本页引用的候选查一次，不全库枚举"
    assert visible == {"p1", "p3"}


async def test_authorize_publications_empty_input_short_circuits() -> None:
    """给定集合为空：直接空结果，连团队键都不查（更不下发 IN ()）。"""
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN)])
    service = _service(crud)

    assert await service.authorize_publications(USER_ID, []) == set()
    assert crud.narrowed == [], "空集合不该发起候选查询"


async def test_authorize_publications_keeps_visibility_semantics() -> None:
    """判定语义不变：命中用户团队的黑名单即被排除，未命中的放行。"""
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_BLOCKED), _candidate("p2", SNAP_OPEN)])
    service = _service(crud)

    visible = await service.authorize_publications(USER_ID, ["p1", "p2"])
    assert visible == {"p2"}, "p1 排除团队命中当前用户 → 不可见"


async def test_dirty_user_id_is_no_permission() -> None:
    """脏 user_id 按无权限处理：返回空集，不查候选（与全量口径一致）。"""
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN)])
    service = _service(crud)
    assert await service.authorize_publications("not-a-number", ["p1"]) == set()
    assert crud.narrowed == []


async def test_rule_parsed_once_per_snapshot_within_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一快照一次请求内只解析一次：候选两条但快照相同 → resolve 只跑一遍。"""
    calls: list[str] = []
    real = gsi_service.resolve_effective_rule

    def _counting(snapshot: str | None) -> EffectiveRule:
        calls.append(snapshot or "")
        return real(snapshot)

    monkeypatch.setattr(gsi_service, "resolve_effective_rule", _counting)
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN), _candidate("p2", SNAP_OPEN)])
    service = _service(crud)

    visible = await service.authorize_publications(USER_ID, ["p1", "p2"])
    assert visible == {"p1", "p2"}
    assert len(calls) == 1, "相同 snapshot 命中缓存，只解析一次"


async def test_memo_not_reused_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """记忆化只在单请求内：两次调用各自重新解析，规则变更立即对下一请求生效。"""
    calls: list[str] = []
    real = gsi_service.resolve_effective_rule

    def _counting(snapshot: str | None) -> EffectiveRule:
        calls.append(snapshot or "")
        return real(snapshot)

    monkeypatch.setattr(gsi_service, "resolve_effective_rule", _counting)
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN)])
    service = _service(crud)

    await service.authorize_publications(USER_ID, ["p1"])
    await service.authorize_publications(USER_ID, ["p1"])
    assert len(calls) == 2, "不跨请求缓存：每次调用各解析一遍"


async def test_list_authorized_publication_ids_unchanged() -> None:
    """全量口径仍走 None 收窄（#07 检索授权不受本次改动影响）。"""
    crud = _FakeCrud({"team-a"}, [_candidate("p1", SNAP_OPEN)])
    service = _service(crud)

    visible = await service.list_authorized_publication_ids(USER_ID)
    assert crud.narrowed == [None], "全量查询不收窄候选"
    assert visible == {"p1"}


async def test_faq_candidates_merge_with_document_candidates() -> None:
    """FAQ 发布单元与文档发布单元走同一可见判定，结果合并返回。"""
    crud = _FakeCrud(
        {"team-a"},
        [
            _candidate("doc-pub", SNAP_OPEN),
            _candidate("faq-pub", SNAP_OPEN, resource_type="faq"),
        ],
    )
    service = _service(crud)

    visible = await service.authorize_publications(USER_ID, ["doc-pub", "faq-pub"])
    assert visible == {"doc-pub", "faq-pub"}


async def test_faq_access_rules_reject_invisible_team_and_expired() -> None:
    """FAQ 生效规则与文档同口径：命中 invisibleTeams 或 expireAt 早于当天即拒绝。"""
    crud = _FakeCrud(
        {"team-a"},
        [
            _candidate("faq-hidden", SNAP_BLOCKED, resource_type="faq"),
            _candidate(
                "faq-expired",
                '{"invisibleTeams": [], "expireAt": "2000-01-01"}',
                resource_type="faq",
            ),
            _candidate(
                "faq-visible",
                '{"invisibleTeams": ["other-team"], "expireAt": "2999-01-01"}',
                resource_type="faq",
            ),
        ],
    )
    service = _service(crud)

    visible = await service.authorize_publications(USER_ID, ["faq-hidden", "faq-expired", "faq-visible"])
    assert visible == {"faq-visible"}
