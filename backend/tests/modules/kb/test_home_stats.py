"""首页统计接口（``/api/v1/kb/home-stats``）的回归测试。

验收断言：

1. **口径自洽**：``publication_total`` 不含墓碑、分类合计与它相等、四态解析任务合计
   等于 ``parse_job_total``——同一响应内的数字必须能互相加总，页面才不会出现两块对不上；
2. **趋势按业务时区分桶**：新写入的发布单元与切片落在「今天」这一格，``dates`` 连续且
   以今天结尾，三个序列与它等长；
3. **最近记录取到最新**：刚插入的发布单元排在最近列表里；
4. **参数边界**：``days`` 超出 1–90 直接 422。

用例打 ``@requires_db``：首页统计要跨七张表聚合，只有真库能验证 SQL 形状；
种子数据自带唯一 ID，结束时物理删除，不依赖其它用例的清理。
"""

from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.database import async_session_factory
from app.modules.kb.chunk.model import KbChunkModel
from app.modules.kb.parse_job.step import PARSE_STEPS
from app.modules.kb.publication.model import KbPublicationModel
from app.utils.time_util import app_timezone

from tests.support import call, requires_db

STATS_PATH = "/api/v1/kb/home-stats"


async def _seed_publication(*, category: str) -> str:
    """插入一条发布单元与一条切片（同一天），返回 ``publication_id`` 供清理。"""
    publication_id = f"home-test-{uuid4().hex}"
    async with async_session_factory() as session, session.begin():
        session.add(
            KbPublicationModel(
                publication_id=publication_id,
                resource_type="document",
                current_revision=1,
                status="active",
                title=f"首页统计回归 {publication_id}",
                category=category,
            )
        )
        session.add(
            KbChunkModel(
                publication_id=publication_id,
                record_id=f"rec-{uuid4().hex}",
                revision=1,
                seq=0,
                content="首页统计回归切片",
                content_hash=uuid4().hex,
            )
        )
    return publication_id


async def _drop_publication(publication_id: str) -> None:
    """物理删除种子数据（先切片后主表，与级联删除顺序一致）。"""
    async with async_session_factory() as session, session.begin():
        await session.execute(
            delete(KbPublicationModel).where(KbPublicationModel.publication_id == publication_id)
        )
        await session.execute(delete(KbChunkModel).where(KbChunkModel.publication_id == publication_id))


@requires_db
async def test_home_stats_is_self_consistent() -> None:
    """未种数据也应自洽：分类合计 = 知识总量，解析四态合计 = 任务总数。"""
    response = await call("GET", f"{STATS_PATH}?days=7")
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["publication_total"] == data["publication_active"] + data["publication_inactive"]
    assert sum(item["value"] for item in data["categories"]) == data["publication_total"]
    assert data["parse_job_total"] == (
        data["parse_queued"] + data["parse_running"] + data["parse_succeeded"] + data["parse_failed"]
    )
    assert 0.0 <= data["no_evidence_rate"] <= 1.0
    if data["turn_total"] == 0:
        assert (data["no_evidence_turns"], data["no_evidence_rate"], data["avg_total_ms"]) == (0, 0.0, None)
    assert len(data["recent_publications"]) <= 5
    assert len(data["recent_chats"]) <= 5


@requires_db
async def test_home_stats_trend_uses_business_days() -> None:
    """``dates`` 连续、以业务时区的今天结尾，三个序列与它等长。"""
    response = await call("GET", f"{STATS_PATH}?days=7")
    assert response.status_code == 200, response.text
    trend = response.json()["data"]["trend"]

    dates = [datetime.strptime(item, "%Y-%m-%d").date() for item in trend["dates"]]
    assert len(dates) == 7
    assert dates[-1] == datetime.now(app_timezone()).date()
    assert all((dates[index + 1] - dates[index]).days == 1 for index in range(len(dates) - 1))
    for series in ("publications", "chunks", "turns"):
        assert len(trend[series]) == len(dates)
        assert all(value >= 0 for value in trend[series])


@requires_db
async def test_home_stats_counts_today_writes_and_lists_latest() -> None:
    """当天的写入计入最后一格，并且出现在最近发布单元里。"""
    publication_id = await _seed_publication(category="首页统计回归")
    try:
        before = (await call("GET", f"{STATS_PATH}?days=1")).json()["data"]
        assert before["trend"]["publications"][-1] >= 1
        assert before["trend"]["chunks"][-1] >= 1
        assert any("首页统计回归" in item["title"] for item in before["recent_publications"])
        assert before["publication_active"] >= 1
    finally:
        await _drop_publication(publication_id)


@requires_db
async def test_home_stats_parse_steps_follow_pipeline_order() -> None:
    """步骤耗时的顺序与流水线口径一致（前端不再自己排序）。"""
    response = await call("GET", f"{STATS_PATH}?days=30")
    assert response.status_code == 200, response.text
    steps = [item["step"] for item in response.json()["data"]["parse_steps"]]

    assert set(steps) <= set(PARSE_STEPS)
    assert steps == [step for step in PARSE_STEPS if step in steps]
    assert all(item["avg_ms"] >= 0 for item in response.json()["data"]["parse_steps"])


@requires_db
async def test_home_stats_rejects_out_of_range_days() -> None:
    """``days`` 越界直接 422：静默截断会让页面以为看到的是自己选的范围。"""
    for days in (0, 91):
        response = await call("GET", f"{STATS_PATH}?days={days}")
        assert response.status_code == 422, response.text


@requires_db
@pytest.mark.parametrize("days", [1, 7, 30, 90])
async def test_home_stats_accepts_in_range_days(days: int) -> None:
    """1–90 的边界值都可用，且趋势长度与请求一致。"""
    response = await call("GET", f"{STATS_PATH}?days={days}")
    assert response.status_code == 200, response.text
    assert len(response.json()["data"]["trend"]["dates"]) == days
