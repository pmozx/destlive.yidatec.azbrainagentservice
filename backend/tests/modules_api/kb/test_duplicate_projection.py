"""重复治理出参投影（#16 / D06 / #17 / #18 / #19）：投影直出响应模型与条件字段口径。

投影由 ``modules_api.kb.duplicate.projection`` 的纯函数直出响应模型实例（字段形状只在响应模型
声明，领域层 ``to_payload`` 只服务内部快照）。这里钉住四件事：

1. 五类响应都由领域对象投影为响应模型，条件字段只在有值时传入；
2. 条件字段（``subtitle`` / ``full_text`` / ``chunk_id`` / ``source_seq``）没给就整键消失，
   而显式给 ``null`` 的 ``next_cursor`` 仍然保留——调用方靠 null 判断分页结束，
   「缺键」与「null」不是一回事；
3. 响应模型自身仍是闸门：领域投影多写的内部键不会漏进响应、缺必填键当场报错；
4. ``subtitle`` 的团队合并去重与「紧跟在 title 后」的序列化位置。
"""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.modules.kb.dup_result.schema import (
    ChunkCheckOutcome,
    ChunkMatch,
    DuplicateCheckOutcome,
    DuplicateCoverage,
    DuplicateGroup,
    DuplicateGroupDetail,
    DuplicateGroupsPage,
    DuplicateHit,
    GroupEvidence,
    MergeConflict,
    MergePreviewOutcome,
    SpotResource,
)
from app.modules_api.kb.duplicate.projection import (
    check_response,
    chunk_check_response,
    group_detail_response,
    group_output,
    groups_response,
    hit_output,
    merge_preview_response,
)
from app.modules_api.kb.duplicate.schema import (
    DuplicateCheckResponse,
    DuplicateGroupsResponse,
)
from app.modules_gsi.km.doc_publication.schema import SbpKmDocPublicationBrief

_RESOURCE = {
    "resource_type": "document",
    "resource_id": "doc-001",
    "record_id": "record-001",
    "content_hash": "sha256:content-001",
    "publication_ids": ["pub-001"],
    "entry_mode": "manual",
}


def _hit(**overrides: object) -> dict[str, object]:
    """一条领域层投影出来的检测项（``DuplicateHit.to_payload`` 的形状）。"""
    payload: dict[str, object] = {
        "hit_id": "hit-1",
        "hit_kind": "doc",
        "resource": dict(_RESOURCE),
        "title": "VPN申请",
        "snippet": "通过服务台提交申请",
        "similarity": 0.91,
        "reason": "标题相近，申请步骤重合。",
    }
    payload.update(overrides)
    return payload


def test_stray_key_from_domain_is_dropped() -> None:
    """领域层的内部键不因为多写一个键就漏进契约。"""
    response = DuplicateCheckResponse.model_validate(
        {
            "request_id": "req-1",
            "is_duplicate": True,
            "similarity": 0.91,
            "score_profile": "gsi-duplicate-v1",
            "matches": [_hit(content_digest="internal-only")],
        }
    )
    dumped = response.model_dump(mode="json", exclude_unset=True)
    assert "content_digest" not in dumped["matches"][0]
    assert dumped["matches"][0]["hit_id"] == "hit-1"


def test_conditional_fields_absent_but_explicit_null_kept() -> None:
    """未给的条件字段整键消失；``next_cursor`` 显式 null 必须保留。"""
    page = DuplicateGroupsResponse.model_validate(
        {
            "request_id": "req-2",
            "result_id": "dup-result-1",
            "expires_at": "2026-10-28T10:30:00+08:00",
            "score_profile": "gsi-duplicate-v1",
            "groups": [
                {
                    "group_id": "dup-group-1",
                    "kind": "doc_similar",
                    "title": "VPN申请",
                    "similarity": 0.91,
                    "score_method": "title_similarity_v1",
                    "reason": "两篇文档标题相近。",
                    "items": [_hit(), _hit(hit_id="hit-2")],
                    "suggested_keep_id": "hit-1",
                }
            ],
            "next_cursor": None,
            "total_groups": 1,
            "coverage": {
                "requested_resources": 2,
                "evaluated_resources": 2,
                "complete": True,
            },
        }
    )
    dumped = page.model_dump(mode="json", exclude_unset=True)
    assert dumped["next_cursor"] is None
    item = dumped["groups"][0]["items"][0]
    assert "subtitle" not in item
    assert "full_text" not in item
    assert "chunk_id" not in item
    assert "source_seq" not in item


def test_missing_required_key_raises() -> None:
    """闸门不是「补空值」：缺 ``score_profile`` 直接报错，免得残缺响应被当成成功。"""
    with pytest.raises(ValidationError):
        DuplicateCheckResponse.model_validate(
            {
                "request_id": "req-3",
                "is_duplicate": False,
                "similarity": 0.0,
                "matches": [],
            }
        )


# ── 纯投影：领域对象 → 响应模型 ─────────────────────────────────────────


def _resource(publication_ids: tuple[str, ...] = ("pub-001",)) -> SpotResource:
    """领域侧内容身份。"""
    return SpotResource(
        resource_type="document",
        resource_id="doc-001",
        record_id="record-001",
        content_hash="sha256:content-001",
        publication_ids=publication_ids,
        entry_mode="manual",
    )


def _briefs() -> dict[str, SbpKmDocPublicationBrief]:
    """一条发布单元的展示信息：两个团队。"""
    return {
        "pub-001": SbpKmDocPublicationBrief(
            publication_id="pub-001",
            doc_id="doc-001",
            record_id="record-001",
            index_status="published",
            teams=("IT团队", "HR团队"),
        )
    }


def _domain_hit(
    *,
    hit_id: str = "hit-1",
    chunk_id: str | None = None,
    source_seq: int | None = None,
    full_text: str | None = None,
) -> DuplicateHit:
    """领域侧检测项，可用参数打开条件字段。"""
    return DuplicateHit(
        hit_id=hit_id,
        hit_kind="chunk" if chunk_id is not None else "doc",
        resource=_resource(),
        title="VPN申请",
        snippet="通过服务台提交申请",
        similarity=0.91,
        reason="标题相近，申请步骤重合。",
        chunk_id=chunk_id,
        source_seq=source_seq,
        full_text=full_text,
    )


def _group(*items: DuplicateHit) -> DuplicateGroup:
    """领域侧重复分组。"""
    return DuplicateGroup(
        group_id="dup-group-1",
        kind="doc_similar",
        title="VPN申请",
        similarity=0.91,
        score_method="title_similarity_v1",
        reason="两篇文档标题相近。",
        items=items,
        suggested_keep_id=items[0].hit_id,
    )


def test_hit_output_conditionals_and_subtitle_order() -> None:
    """命中投影：条件字段有值才传；subtitle 紧跟 title；团队合并去重。"""
    full = hit_output(
        _domain_hit(chunk_id="chunk-1", source_seq=2, full_text="完整正文"),
        _briefs(),
        with_full_text=True,
    ).model_dump(mode="json", exclude_unset=True)

    assert full["subtitle"] == "正式知识 · IT团队、HR团队"
    assert full["chunk_id"] == "chunk-1"
    assert full["source_seq"] == 2
    assert full["full_text"] == "完整正文"
    keys = list(full)
    assert keys.index("subtitle") == keys.index("title") + 1, "subtitle 必须紧跟 title"

    bare = hit_output(_domain_hit(), {}, with_full_text=False).model_dump(mode="json", exclude_unset=True)
    assert set(bare) == {"hit_id", "hit_kind", "resource", "title", "snippet", "similarity", "reason"}
    assert bare["resource"]["publication_ids"] == ["pub-001"]

    empty_teams = hit_output(
        _domain_hit(),
        {"pub-001": SbpKmDocPublicationBrief("pub-001", "doc-001", "record-001", "published")},
        with_full_text=False,
    )
    assert empty_teams.subtitle == "正式知识", "查得到发布单元但无团队名：仍是正式知识"

    no_brief = hit_output(_domain_hit(), {"other": _briefs()["pub-001"]}, with_full_text=False)
    assert "subtitle" not in no_brief.model_dump(exclude_unset=True), "查不到发布单元时整键省略"


def test_hit_output_full_text_defaults_to_empty_string() -> None:
    """详情口径：领域层 full_text 为空时给空串，而不是省略字段。"""
    dumped = hit_output(_domain_hit(full_text=None), {}, with_full_text=True).model_dump(
        mode="json", exclude_unset=True
    )
    assert dumped["full_text"] == ""


def test_group_output_projects_members_with_flag() -> None:
    """分组投影：组头原样映射，列表口径不带全文，详情口径带全文。"""
    group = _group(_domain_hit(), _domain_hit(hit_id="hit-2", full_text="正文二"))

    listed = group_output(group, _briefs(), with_full_text=False).model_dump(mode="json", exclude_unset=True)
    assert listed["group_id"] == "dup-group-1"
    assert listed["suggested_keep_id"] == "hit-1"
    assert all("full_text" not in item for item in listed["items"])
    assert all(item["subtitle"] == "正式知识 · IT团队、HR团队" for item in listed["items"])

    detailed = group_output(group, _briefs(), with_full_text=True).model_dump(mode="json", exclude_unset=True)
    assert [item["full_text"] for item in detailed["items"]] == ["", "正文二"]


def test_check_response_projects_outcome() -> None:
    """#16 投影：命中项列表口径，不出现全文。"""
    outcome = DuplicateCheckOutcome(
        request_id="req-1",
        is_duplicate=True,
        similarity=0.91,
        score_profile="gsi-duplicate-v1",
        matches=(_domain_hit(), _domain_hit(hit_id="hit-2")),
    )
    dumped = check_response(outcome, _briefs()).model_dump(mode="json", exclude_unset=True)

    assert dumped["request_id"] == "req-1"
    assert dumped["is_duplicate"] is True
    assert [item["hit_id"] for item in dumped["matches"]] == ["hit-1", "hit-2"]
    assert all("full_text" not in item for item in dumped["matches"])


def test_chunk_check_response_projects_matches() -> None:
    """D06 投影：候选资源、切片命中与占比原样映射，complete 恒为 true。"""
    target = SpotResource(
        resource_type="document",
        resource_id="doc-002",
        record_id="record-002",
        content_hash="sha256:content-002",
    )
    outcome = ChunkCheckOutcome(
        request_id="req-2",
        candidate=_resource(),
        evaluated_resources=3,
        total_chunks=6,
        matches=(
            ChunkMatch(
                source_seq=1,
                target=target,
                target_seq=2,
                source_content="正文甲",
                target_content="正文乙",
                similarity=0.8,
            ),
        ),
    )
    dumped = chunk_check_response(outcome).model_dump(mode="json", exclude_unset=True)

    assert dumped["complete"] is True
    assert dumped["candidate_resource"]["resource_id"] == "doc-001"
    assert dumped["duplicate_chunks"] == 1
    assert dumped["duplicate_ratio"] == pytest.approx(1 / 6)
    match = dumped["matches"][0]
    assert match["target_resource"]["resource_id"] == "doc-002"
    assert (match["source_seq"], match["target_seq"]) == (1, 2)
    assert (match["source_content"], match["target_content"]) == ("正文甲", "正文乙")


def test_groups_response_keeps_explicit_null_cursor() -> None:
    """#17 投影：next_cursor 显式 null 必须保留；expires_at 转 ISO 8601。"""
    expires = datetime(2026, 10, 28, 10, 30, tzinfo=UTC)
    page = DuplicateGroupsPage(
        request_id="req-3",
        result_id="dup-result-1",
        expires_at=expires,
        score_profile="gsi-duplicate-v1",
        groups=(_group(_domain_hit(), _domain_hit(hit_id="hit-2")),),
        next_cursor=None,
        total_groups=1,
        coverage=DuplicateCoverage(requested_resources=2, evaluated_resources=2),
    )
    dumped = groups_response(page, _briefs()).model_dump(mode="json", exclude_unset=True)

    assert dumped["next_cursor"] is None
    assert dumped["expires_at"] == expires.isoformat()
    assert dumped["coverage"] == {
        "requested_resources": 2,
        "evaluated_resources": 2,
        "complete": True,
    }
    assert "full_text" not in dumped["groups"][0]["items"][0]


def test_group_detail_response_includes_full_text_and_evidence() -> None:
    """#18 投影：成员带全文，依据逐字段映射。"""
    detail = DuplicateGroupDetail(
        request_id="req-4",
        result_id="dup-result-1",
        group=_group(_domain_hit(full_text="正文一"), _domain_hit(hit_id="hit-2", full_text="正文二")),
        evidence=(
            GroupEvidence(
                left_hit_id="hit-1",
                right_hit_id="hit-2",
                basis="title_similarity",
                left_quote="VPN申请",
                right_quote="VPN申请指引",
                explanation="标题相近。",
            ),
        ),
    )
    dumped = group_detail_response(detail, _briefs()).model_dump(mode="json", exclude_unset=True)

    assert [item["full_text"] for item in dumped["group"]["items"]] == ["正文一", "正文二"]
    assert dumped["evidence"][0]["basis"] == "title_similarity"
    assert dumped["evidence"][0]["left_hit_id"] == "hit-1"


def test_merge_preview_response_projects_conflicts_in_order() -> None:
    """#19 投影：冲突保持顺序，hit_ids / warnings 输出为列表。"""
    outcome = MergePreviewOutcome(
        request_id="req-5",
        preview_id="preview-1",
        preview_hash="hash-1",
        title="合并标题",
        answer_html="",
        summary="摘要",
        source_hit_ids=("hit-1", "hit-2"),
        conflicts=(
            MergeConflict(field="summary", description="摘要矛盾", hit_ids=("hit-1", "hit-2")),
            MergeConflict(field="title", description="标题矛盾"),
        ),
        warnings=("存在冲突",),
    )
    dumped = merge_preview_response(outcome).model_dump(mode="json", exclude_unset=True)

    assert dumped["source_hit_ids"] == ["hit-1", "hit-2"]
    assert [conflict["field"] for conflict in dumped["conflicts"]] == ["summary", "title"]
    assert dumped["conflicts"][0]["hit_ids"] == ["hit-1", "hit-2"]
    assert dumped["conflicts"][1]["hit_ids"] == []
    assert dumped["warnings"] == ["存在冲突"]
