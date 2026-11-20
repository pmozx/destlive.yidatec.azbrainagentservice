"""知识发布与检索服务层（03.1 / 03.2 / 03.3 / 03.4 / #07）：校验 → 领域服务 → 回执投影。

本层只做契约相关的事：
1. ``content_hash`` 校验：按本侧固定序列化规则重算（Q9 尚未与 GSI 对齐）；
2. 路径 ``publication_id`` 与正文一致性（03.3/03.4）；
3. 切片投影：``chunk_id`` 原样透传，缺省由领域层按 ``record_id:seq`` 确定性分配；
4. ``cursor`` 解析：游标是不透明字符串，本侧按 ``seq`` 实现（``seq > cursor``）；
5. 领域异常 → 契约错误码：冲突 409 `STALE_REVISION`、不存在 404、越权 403、依赖失败 500；
6. #07 检索：``mode`` 分发下沉到 :meth:`KbRetrievalService.search`（与管理端调试台同一入口），
   本层只做错误码映射：权限数据不可用 → 503（绝不降级全库）；自然语言通道的向量化
   不可用 → 依赖故障（不拿纯字面命中冒充语义结果）。

字段与切片集合的结构校验（非空、chunk_id 唯一、seq 连续、页码合法）在 ``schema.py``。
"""

from app.core.logger import logger
from app.modules.kb.publication.schema import (
    BaselineQuery,
    EntryChunkData,
    EntryDeactivateData,
    EntryDeleteData,
    EntryWriteData,
)
from app.modules.kb.publication.entry_service import (
    EntryConflictError,
    EntryEmbeddingError,
    EntryNotFoundError,
    EntryScopeError,
    KbEntryService,
)
from app.modules.kb.retrieval.schema import SearchQuery
from app.modules.kb.retrieval.service import (
    KbRetrievalService,
    RetrievalAuthorizationUnavailable,
    RetrievalEmbeddingUnavailable,
)

from ...base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CONTEXT_OUT_OF_SCOPE,
    INVALID_REQUEST,
    INTERNAL_ERROR,
    NOT_FOUND,
    STALE_REVISION,
    ContractApiError,
)
from .schema import (
    EntryBaselineChunk,
    EntryDeactivateReceipt,
    EntryDeactivateRequest,
    EntryDeleteReceipt,
    EntryDeleteRequest,
    EntryQueryRequest,
    EntryQueryResponse,
    EntryWriteReceipt,
    EntryWriteRequest,
    SearchHitItem,
    SearchRequest,
    SearchResponse,
    canonical_content_hash,
)

_SERVICE = KbEntryService()
_RETRIEVAL = KbRetrievalService()


def verify_content_hash(payload: EntryWriteRequest) -> None:
    """整包摘要与切片集合必须一致；不一致说明调用方拿的不是同一份批准内容。"""
    expected = canonical_content_hash(payload.chunks)
    if payload.content_hash.strip() != expected:
        raise ContractApiError(
            STALE_REVISION,
            "content_hash 与本次切片集合不一致，请按审批通过的完整切片重新计算后提交。",
        )


def _ensure_path_publication(path_publication_id: str, payload_publication_id: str) -> None:
    if path_publication_id != payload_publication_id:
        raise ContractApiError(INVALID_REQUEST, "路径 publication_id 与正文 publication_id 不一致。")


def _to_write_data(payload: EntryWriteRequest) -> EntryWriteData:
    return EntryWriteData(
        request_id=payload.request_id,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        resource_type=payload.resource_type,
        resource_id=payload.resource_id,
        publication_id=payload.publication_id,
        record_id=payload.record_id,
        version_id=payload.version_id,
        revision=payload.revision,
        knowledge_no=payload.knowledge_no,
        content_hash=payload.content_hash,
        metadata=payload.metadata,
        chunks=_entry_chunks(payload),
        base_record_id=payload.base_record_id,
    )


def _entry_chunks(payload: EntryWriteRequest) -> tuple[EntryChunkData, ...]:
    """切片投影：``chunk_id`` 原样透传，缺省由 :class:`KbEntryService` 按 ``record_id:seq`` 分配。

    分配规则在领域层（切片身份），本层只做形状转换，避免第二处实现。
    """
    return tuple(
        EntryChunkData(
            chunk_id=chunk.chunk_id,
            seq=chunk.seq,
            content=chunk.content,
            heading=chunk.heading,
            page_from=chunk.page_from,
            page_to=chunk.page_to,
        )
        for chunk in payload.chunks
    )


def _after_seq(cursor: str | None) -> int:
    """03.2 游标解析：游标由本侧签发（上一页最后一个切片的 ``seq``），非法游标 400。"""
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
    """领域异常 → 契约错误：service 不感知 HTTP，映射只在这里做。"""
    if isinstance(exc, EntryConflictError):
        return ContractApiError(STALE_REVISION, str(exc))
    if isinstance(exc, EntryNotFoundError):
        return ContractApiError(NOT_FOUND, str(exc))
    if isinstance(exc, EntryScopeError):
        return ContractApiError(CONTEXT_OUT_OF_SCOPE, str(exc))
    if isinstance(exc, EntryEmbeddingError):
        logger.error("知识写入向量化失败：{}", exc)
        return ContractApiError(INTERNAL_ERROR, "向量化依赖暂不可用，请稍后重试。")
    logger.exception("知识发布处理失败：{}", exc)
    return ContractApiError(INTERNAL_ERROR)


async def create_entry(payload: EntryWriteRequest) -> EntryWriteReceipt:
    """03.1：首发 201；publication_id 已存在 → 409。

    Args:
        payload: 03.1 请求体；`content_hash` 已按本侧规则重算核对过。
    """
    verify_content_hash(payload)
    try:
        receipt = await _SERVICE.create(_to_write_data(payload))
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return EntryWriteReceipt(
        request_id=receipt.request_id,
        resource_type=receipt.resource_type,
        resource_id=receipt.resource_id,
        publication_id=receipt.publication_id,
        record_id=receipt.record_id,
        version_id=receipt.version_id,
        revision=receipt.revision,
        success=True,
        content_hash=receipt.content_hash,
        accepted_chunk_count=receipt.accepted_chunk_count,
        searchable=receipt.searchable,
    )


async def query_entry(path_publication_id: str, payload: EntryQueryRequest) -> EntryQueryResponse:
    """03.2：只读已批准快照，支持历史 ``record_id`` 与 ``seq`` 游标分页。

    Args:
        path_publication_id: 路径里的发布单元 ID，作为读取范围。
        payload: 03.2 请求体；`cursor` 是本侧签发的上一页最后一个切片的 `seq`。
    """
    try:
        baseline = await _SERVICE.read_baseline(
            BaselineQuery(
                publication_id=path_publication_id,
                tenant_id=payload.tenant_id,
                user_id=payload.user_id,
                record_id=payload.record_id,
                after_seq=_after_seq(payload.cursor),
                limit=payload.limit,
            )
        )
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return EntryQueryResponse(
        request_id=payload.request_id,
        resource_type=baseline.resource_type,
        resource_id=baseline.resource_id,
        publication_id=baseline.publication_id,
        record_id=baseline.record_id,
        version_id=baseline.version_id,
        revision=baseline.revision,
        knowledge_no=baseline.knowledge_no,
        metadata=baseline.metadata,
        content_hash=baseline.content_hash,
        chunks=[
            EntryBaselineChunk(
                chunk_id=chunk.chunk_id,
                seq=chunk.seq,
                heading=chunk.heading,
                content=chunk.content,
                page_from=chunk.page_from,
                page_to=chunk.page_to,
            )
            for chunk in baseline.chunks
        ],
        searchable=baseline.searchable,
        next_cursor=baseline.next_cursor,
    )


async def revise_entry(path_publication_id: str, payload: EntryWriteRequest) -> EntryWriteReceipt:
    """03.3：路径/正文一致 + base_record_id 与 revision 单调校验，成功 200。

    Args:
        path_publication_id: 路径里的发布单元 ID，必须与正文一致。
        payload: 03.3 请求体；`base_record_id` 是并发基线校验的必需项。
    """
    _ensure_path_publication(path_publication_id, payload.publication_id)
    if payload.base_record_id is None:
        raise ContractApiError(INVALID_REQUEST, "03.3 base_record_id 必填：用于并发基线校验。")
    verify_content_hash(payload)
    try:
        receipt = await _SERVICE.revise(_to_write_data(payload))
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return EntryWriteReceipt(
        request_id=receipt.request_id,
        resource_type=receipt.resource_type,
        resource_id=receipt.resource_id,
        publication_id=receipt.publication_id,
        record_id=receipt.record_id,
        version_id=receipt.version_id,
        revision=receipt.revision,
        success=True,
        content_hash=receipt.content_hash,
        accepted_chunk_count=receipt.accepted_chunk_count,
        searchable=receipt.searchable,
    )


async def delete_entry(path_publication_id: str, payload: EntryDeleteRequest) -> EntryDeleteReceipt:
    """03.4：删除指定 ``record_id`` 的正文与向量，成功 200、`deleted=true`、`searchable=false`。

    Args:
        path_publication_id: 路径里的发布单元 ID，必须与正文一致。
        payload: 03.4 请求体；`reason` 只入审计，不回显。
    """
    _ensure_path_publication(path_publication_id, payload.publication_id)
    data = EntryDeleteData(
        request_id=payload.request_id,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        resource_type=payload.resource_type,
        resource_id=payload.resource_id,
        publication_id=payload.publication_id,
        record_id=payload.record_id,
        version_id=payload.version_id,
        revision=payload.revision,
        reason=payload.reason,
    )
    try:
        receipt = await _SERVICE.delete(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return EntryDeleteReceipt(
        request_id=receipt.request_id,
        resource_type=receipt.resource_type,
        resource_id=receipt.resource_id,
        publication_id=receipt.publication_id,
        record_id=receipt.record_id,
        version_id=receipt.version_id,
        revision=receipt.revision,
        success=True,
        deleted=True,
        searchable=False,
    )


async def deactivate_entry(path_publication_id: str, payload: EntryDeactivateRequest) -> EntryDeactivateReceipt:
    """#20（D05）：停用已生效知识，成功 200、`deactivated=true`、`searchable=false`。

    与 03.4 删除的差别只在「留不留内容」：删除物理清除切片，停用只停召回、保留正文供审计。
    路径与正文的 ``publication_id`` 必须一致，否则改错发布单元而返回值看不出异常。

    Args:
        path_publication_id: 路径里的发布单元 ID，必须与正文一致。
        payload: #20 请求体；`reason` 只入审计，不回显。
    """
    _ensure_path_publication(path_publication_id, payload.publication_id)
    data = EntryDeactivateData(
        request_id=payload.request_id,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        publication_id=payload.publication_id,
        record_id=payload.record_id,
        revision=payload.revision,
        reason=payload.reason,
    )
    try:
        receipt = await _SERVICE.deactivate(data)
    except Exception as exc:
        raise _map_domain_error(exc) from exc
    return EntryDeactivateReceipt(
        request_id=receipt.request_id,
        publication_id=receipt.publication_id,
        record_id=receipt.record_id,
        revision=receipt.revision,
        deactivated=True,
        searchable=False,
    )


# ── #07 关键词 / 自然语言检索 ────────────────────────────────────────


async def search_knowledge_base(payload: SearchRequest) -> SearchResponse:
    """#07：按 ``mode`` 分发两条通道（关键词字面命中 / 自然语言向量 + RRF + 精排）。

    ``no_evidence`` 只在真的没召回时为 true：依赖不可用一律报错，不拿空 ``hits`` 冒充
    「库里没有依据」——那会把联调方引到错的方向。

    授权下推在领域层完成（先算可检索发布单元集合，再在 SQL 里过滤）：
    空集合直接返回空结果；权限数据不可用则 503，不做降级检索。

    Args:
        payload: #07 请求体；`mode` 决定走哪条通道，授权块已由路由依赖校验过。
    """
    query = SearchQuery(
        query=payload.query,
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        limit=payload.limit,
    )
    try:
        result = await _RETRIEVAL.search(payload.mode, query)
    except RetrievalAuthorizationUnavailable as exc:
        raise ContractApiError(AUTHORIZATION_UNAVAILABLE, str(exc)) from exc
    except RetrievalEmbeddingUnavailable as exc:
        logger.error("#07 自然语言检索向量化不可用：{}", exc)
        raise ContractApiError(INTERNAL_ERROR, "向量化依赖暂不可用，请稍后重试。") from exc

    return SearchResponse(
        request_id=payload.request_id,
        hits=[
            SearchHitItem(
                resource_type=hit.resource_type,
                resource_id=hit.resource_id,
                publication_id=hit.publication_id,
                record_id=hit.record_id,
                version_id=hit.version_id,
                revision=hit.revision,
                knowledge_no=hit.knowledge_no,
                chunk_id=hit.chunk_id,
                title=hit.title,
                snippet=hit.snippet,
                page_from=hit.page_from,
                page_to=hit.page_to,
                score=hit.score,
            )
            for hit in result.hits
        ],
        # 条数由 hits 自身推导，两个字段不可能对不上
        returned_count=len(result.hits),
        no_evidence=result.no_evidence,
    )
