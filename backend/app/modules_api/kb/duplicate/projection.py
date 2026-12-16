"""重复治理 `/v1` 出参投影：领域对象直出契约响应模型，字段形状只留在响应模型。

契约层出参的唯一实装。领域层的 ``to_payload`` 降级为内部快照序列化（结果快照落库与读回），
不再参与响应拼装；这里直接构造响应模型实例，条件字段（``subtitle`` / ``full_text`` /
``chunk_id`` / ``source_seq``）只在有值时传入，未传的字段不进 ``model_fields_set``，
路由的 ``response_model_exclude_unset`` 才会把它们整键省略。``next_cursor`` 这类显式给
``null`` 的字段总是显式传入，保留 null——缺键与 null 不是一回事。

本模块是纯计算：不读库、不抛领域异常；GSI 发布单元展示信息（``briefs``）由 service
取好后传入，取不到时传空映射即自然省略 ``subtitle``。
"""

from collections.abc import Mapping

from app.modules.kb.dup_result.schema import (
    ChunkCheckOutcome,
    ChunkMatch,
    DuplicateCheckOutcome,
    DuplicateCoverage as DomainCoverage,
    DuplicateGroup,
    DuplicateGroupDetail,
    DuplicateGroupsPage,
    DuplicateHit,
    GroupEvidence,
    MergeConflict,
    MergePreviewOutcome,
    SpotResource,
)
from app.modules_gsi.km.doc_publication.schema import SbpKmDocPublicationBrief, publication_subtitle

from .schema import (
    ChunkCheckMatch,
    ChunkCheckResponse,
    DuplicateCheckResponse,
    DuplicateCoverage,
    DuplicateGroupDetailResponse,
    DuplicateGroupItem,
    DuplicateGroupsResponse,
    DuplicateHitItem,
    GroupEvidenceItem,
    GovernanceResourceOutput,
    MergeConflictItem,
    MergePreviewResponse,
)


def resource_output(resource: SpotResource) -> GovernanceResourceOutput:
    """内容身份投影：请求与响应同构的六字段。

    Args:
        resource: 领域侧的内容身份。

    Returns:
        GovernanceResourceOutput: 契约响应里的内容身份。
    """
    return GovernanceResourceOutput(
        resource_type=resource.resource_type,
        resource_id=resource.resource_id,
        record_id=resource.record_id,
        content_hash=resource.content_hash,
        publication_ids=list(resource.publication_ids),
        entry_mode=resource.entry_mode,
    )


def _subtitle_of(item: DuplicateHit, briefs: Mapping[str, SbpKmDocPublicationBrief]) -> str | None:
    """一条命中的副标题：把该内容全部发布单元的团队名合并去重（口径见 ``publication_subtitle``）。

    Args:
        item: 领域侧的检测项。
        briefs: 发布单元标识到展示信息的映射。

    Returns:
        str | None: 副标题；查不到任何发布单元或团队名为空时为 ``None``。
    """
    teams: list[str] = []
    matched = False
    for publication_id in item.resource.publication_ids:
        brief = briefs.get(publication_id)
        if brief is None:
            continue
        matched = True
        for team in brief.teams:
            if team and team not in teams:
                teams.append(team)
    return publication_subtitle(teams) if matched else None


def hit_output(
    hit: DuplicateHit,
    briefs: Mapping[str, SbpKmDocPublicationBrief],
    *,
    with_full_text: bool,
) -> DuplicateHitItem:
    """检测项投影：条件字段只在有值时传入，未传时序列化整键消失。

    Args:
        hit: 领域侧的检测项。
        briefs: 发布单元标识到展示信息的映射。
        with_full_text: 是否给出完整比较文本（详情与预览给，列表省略）。

    Returns:
        DuplicateHitItem: 契约响应里的检测项。
    """
    optional: dict[str, object] = {}
    subtitle = _subtitle_of(hit, briefs)
    if subtitle is not None:
        optional["subtitle"] = subtitle
    if hit.chunk_id is not None:
        optional["chunk_id"] = hit.chunk_id
    if hit.source_seq is not None:
        optional["source_seq"] = hit.source_seq
    if with_full_text:
        optional["full_text"] = hit.full_text or ""
    return DuplicateHitItem(
        hit_id=hit.hit_id,
        hit_kind=hit.hit_kind,
        resource=resource_output(hit.resource),
        title=hit.title,
        snippet=hit.snippet,
        similarity=hit.similarity,
        reason=hit.reason,
        **optional,
    )


def group_output(
    group: DuplicateGroup,
    briefs: Mapping[str, SbpKmDocPublicationBrief],
    *,
    with_full_text: bool,
) -> DuplicateGroupItem:
    """重复分组投影：组头字段原样映射，成员逐个走检测项投影。

    Args:
        group: 领域侧的重复分组。
        briefs: 发布单元标识到展示信息的映射。
        with_full_text: 是否给成员附完整比较文本。

    Returns:
        DuplicateGroupItem: 契约响应里的重复分组。
    """
    return DuplicateGroupItem(
        group_id=group.group_id,
        kind=group.kind,
        title=group.title,
        similarity=group.similarity,
        score_method=group.score_method,
        reason=group.reason,
        items=[hit_output(item, briefs, with_full_text=with_full_text) for item in group.items],
        suggested_keep_id=group.suggested_keep_id,
    )


def check_response(
    outcome: DuplicateCheckOutcome,
    briefs: Mapping[str, SbpKmDocPublicationBrief],
) -> DuplicateCheckResponse:
    """#16 保存前查重响应投影：命中项按列表口径省略全文。

    Args:
        outcome: 领域侧的查重结果。
        briefs: 发布单元标识到展示信息的映射。

    Returns:
        DuplicateCheckResponse: #16 响应模型。
    """
    return DuplicateCheckResponse(
        request_id=outcome.request_id,
        is_duplicate=outcome.is_duplicate,
        similarity=outcome.similarity,
        score_profile=outcome.score_profile,
        matches=[hit_output(item, briefs, with_full_text=False) for item in outcome.matches],
    )


def _chunk_match_output(match: ChunkMatch) -> ChunkCheckMatch:
    """切片命中投影：两侧正文原样回传。

    Args:
        match: 领域侧的一对切片命中。

    Returns:
        ChunkCheckMatch: 契约响应里的切片命中。
    """
    return ChunkCheckMatch(
        source_seq=match.source_seq,
        target_resource=resource_output(match.target),
        target_seq=match.target_seq,
        source_content=match.source_content,
        target_content=match.target_content,
        similarity=match.similarity,
    )


def chunk_check_response(outcome: ChunkCheckOutcome) -> ChunkCheckResponse:
    """D06 切片查重响应投影：``complete`` 恒为 true，失败走错误码而非空数组。

    Args:
        outcome: 领域侧的切片查重结果。

    Returns:
        ChunkCheckResponse: D06 响应模型。
    """
    return ChunkCheckResponse(
        request_id=outcome.request_id,
        candidate_resource=resource_output(outcome.candidate),
        complete=True,
        evaluated_resources=outcome.evaluated_resources,
        total_chunks=outcome.total_chunks,
        duplicate_chunks=outcome.duplicate_chunks,
        duplicate_ratio=outcome.duplicate_ratio,
        matches=[_chunk_match_output(match) for match in outcome.matches],
    )


def _coverage_output(coverage: DomainCoverage) -> DuplicateCoverage:
    """覆盖度投影：只代表指定范围完整。

    Args:
        coverage: 领域侧的覆盖度。

    Returns:
        DuplicateCoverage: 契约响应里的覆盖度。
    """
    return DuplicateCoverage(
        requested_resources=coverage.requested_resources,
        evaluated_resources=coverage.evaluated_resources,
        complete=coverage.complete,
    )


def groups_response(
    page: DuplicateGroupsPage,
    briefs: Mapping[str, SbpKmDocPublicationBrief],
) -> DuplicateGroupsResponse:
    """#17 分组查询响应投影：``next_cursor`` 显式传入（含 ``None``）以保留 null。

    Args:
        page: 领域侧的一页分组结果。
        briefs: 发布单元标识到展示信息的映射。

    Returns:
        DuplicateGroupsResponse: #17 响应模型。
    """
    return DuplicateGroupsResponse(
        request_id=page.request_id,
        result_id=page.result_id,
        expires_at=page.expires_at.isoformat(),
        score_profile=page.score_profile,
        groups=[group_output(group, briefs, with_full_text=False) for group in page.groups],
        next_cursor=page.next_cursor,
        total_groups=page.total_groups,
        coverage=_coverage_output(page.coverage),
    )


def _evidence_output(evidence: GroupEvidence) -> GroupEvidenceItem:
    """成对原文依据投影。

    Args:
        evidence: 领域侧的一对原文依据。

    Returns:
        GroupEvidenceItem: 契约响应里的依据项。
    """
    return GroupEvidenceItem(
        left_hit_id=evidence.left_hit_id,
        right_hit_id=evidence.right_hit_id,
        basis=evidence.basis,
        left_quote=evidence.left_quote,
        right_quote=evidence.right_quote,
        explanation=evidence.explanation,
    )


def group_detail_response(
    detail: DuplicateGroupDetail,
    briefs: Mapping[str, SbpKmDocPublicationBrief],
) -> DuplicateGroupDetailResponse:
    """#18 分组详情响应投影：成员带完整比较文本。

    Args:
        detail: 领域侧的分组详情。
        briefs: 发布单元标识到展示信息的映射。

    Returns:
        DuplicateGroupDetailResponse: #18 响应模型。
    """
    return DuplicateGroupDetailResponse(
        request_id=detail.request_id,
        result_id=detail.result_id,
        group=group_output(detail.group, briefs, with_full_text=True),
        evidence=[_evidence_output(evidence) for evidence in detail.evidence],
    )


def _conflict_output(conflict: MergeConflict) -> MergeConflictItem:
    """合并冲突投影。

    Args:
        conflict: 领域侧的一条合并冲突。

    Returns:
        MergeConflictItem: 契约响应里的冲突项。
    """
    return MergeConflictItem(
        field=conflict.field,
        description=conflict.description,
        hit_ids=list(conflict.hit_ids),
    )


def merge_preview_response(outcome: MergePreviewOutcome) -> MergePreviewResponse:
    """#19 合并预览响应投影：冲突保持领域层给出的顺序。

    Args:
        outcome: 领域侧的合并预览结果。

    Returns:
        MergePreviewResponse: #19 响应模型。
    """
    return MergePreviewResponse(
        request_id=outcome.request_id,
        preview_id=outcome.preview_id,
        preview_hash=outcome.preview_hash,
        title=outcome.title,
        answer_html=outcome.answer_html,
        summary=outcome.summary,
        source_hit_ids=list(outcome.source_hit_ids),
        conflicts=[_conflict_output(conflict) for conflict in outcome.conflicts],
        warnings=list(outcome.warnings),
    )
