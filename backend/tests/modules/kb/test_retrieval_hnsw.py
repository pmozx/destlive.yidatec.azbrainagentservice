"""#07 查询期 HNSW 参数回归（#03）：``SET LOCAL`` 只作用于当前事务，离场回默认。

pgvector 的 GUC 在扩展库首次用到 ``vector`` 类型时才注册，直接 ``SHOW`` 会报
「unrecognized configuration parameter」，所以两个会话都先预热一次。断言行为而不是语句：
向量查询之后本会话能看到配置值，新会话（事务结束）回到基线——进程级常驻是明确不做的。
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.setting import settings
from app.core.database import async_session_factory
from app.modules.kb.retrieval.crud import KbSearchCRUD

from tests.support import requires_db

from tests.modules.kb.search_support import TENANT, ready as _ready


def _vector() -> list[float]:
    vector = [0.0] * settings.VECTOR_DIM
    vector[0] = 1.0
    return vector


async def _show(session: AsyncSession, name: str) -> str:
    return str((await session.execute(text(f"SHOW {name}"))).scalar())


@requires_db
async def test_vector_query_sets_hnsw_gucs_for_current_transaction_only() -> None:
    await _ready()

    async with async_session_factory() as session:
        await session.execute(text("SELECT '[0]'::vector"))
        baseline_ef = await _show(session, "hnsw.ef_search")
        baseline_scan = await _show(session, "hnsw.iterative_scan")

    async with async_session_factory() as session:
        # 授权集合非空才会走到向量查询（空集合在应用层就短路了）；不存在的 ID 不影响参数下发
        await KbSearchCRUD(session).vector_candidates(
            embedding=_vector(),
            tenant_id=TENANT,
            publication_ids={"pub-hnsw-settings-probe"},
            limit=1,
            min_score=0.0,
        )
        assert await _show(session, "hnsw.ef_search") == str(settings.SEARCH_HNSW_EF_SEARCH)
        assert await _show(session, "hnsw.iterative_scan") == settings.SEARCH_HNSW_ITERATIVE_SCAN

    async with async_session_factory() as session:
        await session.execute(text("SELECT '[0]'::vector"))
        assert await _show(session, "hnsw.ef_search") == baseline_ef
        assert await _show(session, "hnsw.iterative_scan") == baseline_scan
