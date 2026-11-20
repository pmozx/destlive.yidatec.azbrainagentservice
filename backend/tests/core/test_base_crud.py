"""分页基座的行为测试（spec 的接缝 2：给定 ``Query`` 与 ``PageRequest``，返回什么分页结果）。

两件事在这里被钉住，都断言返回值而不是拼出来的条件列表：

1. 台账类表没有 ``updated_time`` 列（nonce / idempotency / request_log / auth_cache /
   parse_result / eval_case），而 ``BaseQueryParam`` 无条件继承它：按时间范围过滤必须
   「不筛选」，而不是 ``AttributeError`` → 500。
2. 页码与 ``has_next`` 由请求与总数派生：首页、末页、越界页；排序字段全部非法时退回
   主键升序，保证分页结果始终有序。

用例走真实数据库（沿用仓库既有的「库不可达则跳过」判定），落库的数据按租户号回收。
"""

import uuid

from sqlalchemy import delete

from app.core.database import async_session_factory
from app.core.query import Condition, PageRequest, Query
from app.modules.kb.bootstrap import ensure_tables
from app.modules.kb.publication.crud import KbPublicationCRUD
from app.modules.kb.publication.model import KbPublicationModel
from app.modules.system.access_trace.schema import NonceQueryParam
from app.modules.system.nonce.crud import SystemNonceCRUD
from tests.support import requires_db

#: 时间范围用数组形式传入，归一化后是闭区间条件
TIME_RANGE = ["2026-01-01 00:00:00", "2026-01-02 00:00:00"]

#: 本文件造的发布单元按这个租户号回收，不碰库里其它数据
TENANT_PREFIX = "test-base-crud"


async def _seed_publications(count: int = 3) -> str:
    """插入 ``count`` 行发布单元，返回用于筛选与回收的租户号。"""
    await ensure_tables()
    tenant = f"{TENANT_PREFIX}-{uuid.uuid4().hex[:8]}"
    async with async_session_factory() as session, session.begin():
        session.add_all(
            KbPublicationModel(
                publication_id=f"pub-{uuid.uuid4().hex[:12]}",
                tenant_id=tenant,
                resource_id=f"doc-{seq}",
                resource_type="document",
                current_revision=0,
                status="active",
                title=f"分页用例 {seq}",
            )
            for seq in range(count)
        )
    return tenant


async def _drop_publications(tenant: str) -> None:
    """按租户号回收本文件造的数据。"""
    async with async_session_factory() as session, session.begin():
        await session.execute(delete(KbPublicationModel).where(KbPublicationModel.tenant_id == tenant))


@requires_db
async def test_page_returns_first_slice_and_reports_next() -> None:
    """首页：只给当页条数，``has_next`` 由总数派生。"""
    tenant = await _seed_publications()
    try:
        async with async_session_factory() as session:
            page = await KbPublicationCRUD(session).page(
                PageRequest(page_no=1, page_size=2),
                query=Query.empty().with_condition("tenant_id", Condition.eq(tenant)),
            )
    finally:
        await _drop_publications(tenant)

    assert page.total == 3
    assert len(page.items) == 2
    assert (page.page_no, page.page_size) == (1, 2)
    assert page.has_next is True


@requires_db
async def test_page_returns_last_slice_and_stops() -> None:
    """末页：不满一页也没有下一页。"""
    tenant = await _seed_publications()
    try:
        async with async_session_factory() as session:
            page = await KbPublicationCRUD(session).page(
                PageRequest(page_no=2, page_size=2),
                query=Query.empty().with_condition("tenant_id", Condition.eq(tenant)),
            )
    finally:
        await _drop_publications(tenant)

    assert len(page.items) == 1
    assert page.has_next is False


@requires_db
async def test_page_beyond_last_slice_keeps_requested_page_no() -> None:
    """越界页：返回空页，页码仍是调用方要的那一页（不从偏移量反推成最后一页）。"""
    tenant = await _seed_publications()
    try:
        async with async_session_factory() as session:
            page = await KbPublicationCRUD(session).page(
                PageRequest(page_no=9, page_size=2),
                query=Query.empty().with_condition("tenant_id", Condition.eq(tenant)),
            )
    finally:
        await _drop_publications(tenant)

    assert page.total == 3
    assert page.items == []
    assert page.page_no == 9
    assert page.has_next is False


@requires_db
async def test_order_falls_back_to_primary_key_when_all_fields_invalid() -> None:
    """排序字段全部非法：不 500、不丢排序，退回主键升序。"""
    tenant = await _seed_publications()
    try:
        async with async_session_factory() as session:
            page = await KbPublicationCRUD(session).page(
                PageRequest(page_no=1, page_size=10, order_by=(("不存在的列", "desc"),)),
                query=Query.empty().with_condition("tenant_id", Condition.eq(tenant)),
            )
    finally:
        await _drop_publications(tenant)

    ids = [row.id for row in page.items]
    assert ids == sorted(ids)


@requires_db
async def test_time_range_on_table_without_the_column_is_a_noop() -> None:
    """台账表没有 ``updated_time``：带时间范围的查询照常返回，且结果与不带时一致。"""
    query = Query.of(NonceQueryParam(updated_time=TIME_RANGE))
    # 条件确实进了 Query——否则这个用例什么都没验
    assert "updated_time" in query.conditions

    async with async_session_factory() as session:
        crud = SystemNonceCRUD(session)
        filtered = await crud.page(PageRequest(page_no=1, page_size=10), query=query)
        plain = await crud.page(PageRequest(page_no=1, page_size=10))

    assert filtered.total == plain.total
    assert [row.id for row in filtered.items] == [row.id for row in plain.items]


@requires_db
async def test_get_applies_raw_only_condition() -> None:
    """只有原始条件的查询必须真的进 SQL：不命中时返回 ``None``，而不是「不筛选」。

    ``chat_session.crud.get_owned`` 就是用 ``merge_raw([status != deleted])`` 表达软删过滤，
    一旦原始条件被当真值丢掉，已删会话会重新出现在 #10 / #11 / #13 的查询里。
    """
    tenant = await _seed_publications()
    try:
        async with async_session_factory() as session:
            crud = KbPublicationCRUD(session)
            hit = await crud.get(query=Query.empty().merge_raw([KbPublicationModel.tenant_id == tenant]))
            miss = await crud.get(
                query=Query.empty().merge_raw([KbPublicationModel.tenant_id == "no-such-tenant"])
            )
    finally:
        await _drop_publications(tenant)

    assert hit is not None
    assert hit.tenant_id == tenant
    assert miss is None, "原始条件被丢掉时会退回「查全表第一条」"
