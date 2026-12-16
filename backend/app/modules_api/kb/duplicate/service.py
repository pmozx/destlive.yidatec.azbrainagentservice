"""重复治理契约服务（#16–#19 / D06）：请求投影 → 领域编排 → 响应投影与错误码映射。

请求投影与容量校验已下沉到 ``app.modules.kb.dup_result``（``ScopeData.from_payload`` /
``GovernanceItem.from_payload``，容量取 ``settings.DUP_MAX_SCOPE_ITEMS``），检测算法与存储本来就在
那里。本层只剩三件事：

1. **错误码映射**：领域异常 → 契约码（400/403/404/409/413），领域层不感知 HTTP；
2. **业务数据补齐**：``items[].subtitle`` 需要 GSI 的受众团队（``modules_gsi``），
   两个领域包不互相 import，只在契约层汇合；这里只负责读展示信息（IO），取不到就传空映射；
3. **响应投影**：交给 ``projection.py`` 把领域结果直出为响应模型实例（字段形状由响应模型
   声明，条件字段只在有值时传入，路由按 ``response_model_exclude_unset`` 序列化）。

``subtitle`` 是可选的展示字段：GSI 表读失败只丢副标题并记日志，**不能让治理请求失败**——
治理范围与内容一致性已经由领域层保证，展示信息缺失不影响“有没有重复”的结论。
"""

from app.core.agents import ignore_model_key
from app.core.database import async_session_factory
from app.core.logger import logger
from app.modules.kb.dup_result.errors import (
    DupInvalidRequestError,
    DupResultExpiredError,
    DupResultNotFoundError,
    DupResultTooLargeError,
    DupScopeDeniedError,
    DupScopeTooLargeError,
    DupSourceChangedError,
)
from app.modules.kb.dup_result.schema import (
    ChunkCheckData,
    DuplicateCheckData,
    DuplicateGroupQuery,
    DuplicateGroupsQuery,
    DuplicateHit,
    GovernanceItem,
    MergeActionData,
    MergePreviewData,
    ScopeData,
    SpotResource,
)
from app.modules.kb.dup_result.service import KbDupResultService
from app.modules_gsi.km.doc_publication.schema import SbpKmDocPublicationBrief
from app.modules_gsi.km.doc_publication.service import SbpKmDocPublicationService

from ...base.errors import (
    GOVERNANCE_SCOPE_DENIED,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    NOT_FOUND,
    PAYLOAD_TOO_LARGE,
    RESULT_EXPIRED,
    RESULT_TOO_LARGE,
    SOURCE_CHANGED,
    ContractApiError,
)
from .projection import (
    check_response,
    chunk_check_response,
    group_detail_response,
    groups_response,
    merge_preview_response,
)
from .schema import (
    ChunkCheckRequest,
    ChunkCheckResponse,
    DuplicateCheckRequest,
    DuplicateCheckResponse,
    DuplicateGroupDetailResponse,
    DuplicateGroupQueryRequest,
    DuplicateGroupsQueryRequest,
    DuplicateGroupsResponse,
    MergePreviewRequest,
    MergePreviewResponse,
)

_SERVICE = KbDupResultService()


# ── 游标与错误码映射 ─────────────────────────────────────────────────


def _after_cursor(cursor: str | None) -> int:
    """#17 游标由本侧签发（上一页末尾的偏移量），非法游标 400 而不是从头再来。"""
    if cursor is None:
        return 0
    try:
        value = int(cursor)
    except (TypeError, ValueError) as exc:
        raise ContractApiError(INVALID_REQUEST, "cursor 无效：请原样回传上一页的 next_cursor。") from exc
    if value < 0:
        raise ContractApiError(INVALID_REQUEST, "cursor 无效：请原样回传上一页的 next_cursor。")
    return value


def _map_domain_error(exc: Exception) -> ContractApiError:
    """领域异常 → 契约错误码（§九）：只在契约层做映射，领域层不感知 HTTP。"""
    if isinstance(exc, DupScopeTooLargeError):
        # 容量超限：契约要求 413 且不静默截断，不能退化成 400
        return ContractApiError(PAYLOAD_TOO_LARGE, str(exc))
    if isinstance(exc, DupScopeDeniedError):
        return ContractApiError(GOVERNANCE_SCOPE_DENIED, str(exc))
    if isinstance(exc, DupResultTooLargeError):
        # D06 命中证据超限：契约要求 413 RESULT_TOO_LARGE，不能用截断后的 200 冒充完整结果
        return ContractApiError(RESULT_TOO_LARGE, str(exc))
    if isinstance(exc, DupSourceChangedError):
        return ContractApiError(SOURCE_CHANGED, str(exc))
    if isinstance(exc, DupResultExpiredError):
        return ContractApiError(RESULT_EXPIRED, str(exc))
    if isinstance(exc, DupResultNotFoundError):
        return ContractApiError(NOT_FOUND, str(exc))
    if isinstance(exc, DupInvalidRequestError):
        return ContractApiError(INVALID_REQUEST, str(exc))
    logger.exception("重复治理处理失败：{}", exc)
    return ContractApiError(INTERNAL_ERROR)


# ── 业务数据补齐（subtitle 的输入） ─────────────────────────────────


def _publication_ids(items: list[DuplicateHit] | tuple[DuplicateHit, ...]) -> list[str]:
    """收集需要查团队名的发布单元（去重保序，空 ID 不查）。"""
    seen: list[str] = []
    for item in items:
        for publication_id in item.resource.publication_ids:
            if publication_id and publication_id not in seen:
                seen.append(publication_id)
    return seen


async def _briefs(items: list[DuplicateHit] | tuple[DuplicateHit, ...]) -> dict[str, SbpKmDocPublicationBrief]:
    """读 GSI 发布单元展示信息；失败只降级掉副标题并记日志（见模块 docstring）。"""
    publication_ids = _publication_ids(items)
    if not publication_ids:
        return {}
    try:
        async with async_session_factory() as session:
            return await SbpKmDocPublicationService(session).map_briefs(publication_ids)
    except Exception as exc:
        logger.warning("重复治理：读取 GSI 发布单元展示信息失败，本次省略 subtitle：{}", exc)
        return {}


# ── #16 保存前查重 ───────────────────────────────────────────────────


async def check_duplicates(payload: DuplicateCheckRequest) -> DuplicateCheckResponse:
    """D01：候选内容 vs 授权范围，只报命中，不写任何表、不阻止保存。

    Args:
        payload: #16 请求体；候选只参与本次比较，不落正式索引。

    Returns:
        命中项已补齐 ``subtitle`` 的响应；阈值判定与相似度由领域层给出。
    """
    try:
        data = DuplicateCheckData(
            request_id=payload.request_id,
            tenant_id=payload.tenant_id,
            user_id=payload.user_id,
            candidate=GovernanceItem.from_payload(payload.candidate),
            scope=ScopeData.from_payload(payload.scope),
            score_profile=payload.score_profile,
            kinds=tuple(payload.kinds),
        )
        outcome = await _SERVICE.check(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    briefs = await _briefs(outcome.matches)
    return check_response(outcome, briefs)


# ── D06 单篇知识切片查重 ──────────────────────────────────


async def check_chunk_duplicates(payload: ChunkCheckRequest) -> ChunkCheckResponse:
    """D06：当前知识 vs 授权范围内其余知识，按切片给出命中证据与重复占比。

    与 D01 的差异是「比什么」：D01 看整篇是否重复、只报命中项；这里逐对切片算相似度，
    ``duplicate_chunks`` 按 ``source_seq`` 去重（同一片命中多篇只算一片），
    所以 GSI 能直接回答「这篇有几成片段是别处已有的内容」。

    不写任何表：结果只对本次 scope 成立，scope 时限 120 秒，没有可复用的快照。
    同样也不占幂等键：纯读计算，同 request_id + 同正文天然得到同一结果，
    存一份大体积回执进幂等台账没有收益（与 D01 一致）。

    Args:
        payload: D06 请求体；``candidate_resource`` 必须与 ``scope.resources`` 中一项完全一致。

    Returns:
        命中证据与重复切片占比；``complete`` 恒为 true，失败一律走错误码。
    """
    try:
        data = ChunkCheckData(
            request_id=payload.request_id,
            tenant_id=payload.tenant_id,
            user_id=payload.user_id,
            candidate=SpotResource.from_payload(payload.candidate_resource),
            scope=ScopeData.from_payload(payload.scope),
        )
        outcome = await _SERVICE.chunk_check(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return chunk_check_response(outcome)


# ── #17 查询重复分组 ─────────────────────────────────────────────────


async def query_duplicate_groups(payload: DuplicateGroupsQueryRequest) -> DuplicateGroupsResponse:
    """D02：首查全量检测并落 30 分钟只读快照，翻页只读同一份快照。

    Args:
        payload: #17 请求体；``cursor`` 是本侧签发的偏移量，首次省略。

    Returns:
        一页分组与全量分组数；``next_cursor`` 结束时为 null（不是缺键）。
    """
    cursor = _after_cursor(payload.cursor)
    try:
        data = DuplicateGroupsQuery(
            request_id=payload.request_id,
            tenant_id=payload.tenant_id,
            user_id=payload.user_id,
            scope=ScopeData.from_payload(payload.scope),
            kinds=tuple(payload.kinds),
            score_profile=payload.score_profile,
            result_id=payload.result_id,
            cursor=cursor,
            limit=payload.limit,
        )
        page = await _SERVICE.groups(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    briefs = await _briefs([item for group in page.groups for item in group.items])
    return groups_response(page, briefs)


# ── #18 分组详情与对比依据 ───────────────────────────────────────────


async def query_duplicate_group_detail(group_id: str, payload: DuplicateGroupQueryRequest) -> DuplicateGroupDetailResponse:
    """D03：快照分组 + 实时来源补齐全文与证据；成员被修订则 409，不回旧缓存正文。

    Args:
        group_id: 路径里的分组标识，必须属于 ``payload.result_id`` 那份快照。
        payload: #18 请求体；``scope`` 是本次重新签发的治理范围。

    Returns:
        组内成员全文与成对证据；``full_text`` 在这里必返，列表接口才省略。
    """
    data = DuplicateGroupQuery(
        request_id=payload.request_id,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        result_id=payload.result_id,
        group_id=group_id,
        scope=ScopeData.from_payload(payload.scope),
    )
    try:
        detail = await _SERVICE.group_detail(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    briefs = await _briefs(detail.group.items)
    return group_detail_response(detail, briefs)


# ── #19 合并预览 ─────────────────────────────────────────────────────


async def generate_merge_preview(payload: MergePreviewRequest) -> MergePreviewResponse:
    """D04：按人工指定的主项与处置动作生成草稿态预览，不写正式索引。

    Args:
        payload: #19 请求体；``actions`` 覆盖组内每个成员且每个成员只有一个处置动作。

    Returns:
        预览标识与处置摘要；``conflicts`` 保持领域层给出的顺序，等人工处理。
    """
    # model_key 已废弃：保留字段与校验，取值不参与生成（模型只由 AI 侧配置表维护）
    ignore_model_key(payload.model_key, surface="#19 合并预览")
    data = MergePreviewData(
        request_id=payload.request_id,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        result_id=payload.result_id,
        group_id=payload.group_id,
        scope=ScopeData.from_payload(payload.scope),
        keep_hit_id=payload.keep_hit_id,
        actions=tuple(
            MergeActionData(
                target_hit_id=action.target_hit_id,
                action=action.action,
                merged_answer_html=action.merged_answer_html,
            )
            for action in payload.actions
        ),
        prompt_text=payload.prompt_text,
        model_key=payload.model_key,
    )
    try:
        outcome = await _SERVICE.preview(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return merge_preview_response(outcome)


__all__ = [
    "check_chunk_duplicates",
    "check_duplicates",
    "generate_merge_preview",
    "query_duplicate_group_detail",
    "query_duplicate_groups",
]
