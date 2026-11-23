"""首页统计服务：把跨表聚合拼成页面一次刷新就能用的结构。

分工：CRUD 只回答「某张表里数出来是多少」，本层负责**口径**——哪些状态进分母、
Top N 之外的尾巴怎么合、UTC 时间戳落在业务时区的哪一天。页面拿到响应后不再二次换算，
否则同一个数字会因为「在哪儿算」而出现两个版本。
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.time_util import app_timezone, to_app_datetime

from ..chat_metric.crud import KbChatTurnMetricCRUD
from ..chat_session.model import KbChatSessionModel
from ..chat_session.schema import SESSION_DELETED
from ..parse_job.model import PARSE_FAILED, PARSE_QUEUED, PARSE_RUNNING, PARSE_SUCCEEDED
from ..parse_job.step import PARSE_STEPS
from ..publication.schema import PUBLICATION_ACTIVE, PUBLICATION_DELETED, PUBLICATION_INACTIVE
from .crud import KbHomeStatsCRUD
from .schema import (
    KbHomeCategoryOutSchema,
    KbHomeParseStepOutSchema,
    KbHomeRecentChatOutSchema,
    KbHomeRecentPublicationOutSchema,
    KbHomeStatsOutSchema,
    KbHomeStatsQueryParam,
    KbHomeTrendOutSchema,
)

#: 最近记录条数：首页是导航入口，不是列表页
RECENT_LIMIT = 5
#: 分类 Top N：与页面横向条形图的可读高度对齐，其余合进「其他」
CATEGORY_LIMIT = 5
#: Top N 之外的合计段名
OTHER_CATEGORY = "其他"


class KbHomeStatsService:
    """首页统计服务（只读）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = KbHomeStatsCRUD(db)

    async def overview(self, search: KbHomeStatsQueryParam) -> KbHomeStatsOutSchema:
        """汇总首页所需的指标、趋势与最近记录。

        十几条聚合语句串行执行：它们共用同一个请求事务，并发执行并不能省下连接，
        只会把失败时的现场搅乱。单次刷新在毫秒级，页面也不需要更细的粒度。

        Args:
            search: 查询参数；``days`` 决定趋势长度与解析耗时的回溯窗口。

        Returns:
            KbHomeStatsOutSchema: 页面一次渲染所需的全部数据。
        """
        days = search.days
        today = datetime.now(app_timezone()).date()
        first_day = today - timedelta(days=days - 1)
        since = datetime.combine(first_day, time.min, tzinfo=app_timezone()).astimezone(UTC)

        publication_counts = await self.crud.publication_status_counts()
        active = publication_counts.get(PUBLICATION_ACTIVE, 0)
        inactive = publication_counts.get(PUBLICATION_INACTIVE, 0)
        deleted = publication_counts.get(PUBLICATION_DELETED, 0)
        # 知识总量不含墓碑：删除行只是拒绝复活的痕迹，算进分母会让 KPI 虚高
        total = active + inactive

        parse_counts = await self.crud.parse_status_counts()
        chat = await KbChatTurnMetricCRUD(self.db).summary([KbChatSessionModel.status != SESSION_DELETED])

        dates = [first_day + timedelta(days=offset) for offset in range(days)]
        trend = KbHomeTrendOutSchema(
            dates=[day.isoformat() for day in dates],
            publications=self._bucket(await self.crud.publication_times_since(since=since), dates),
            chunks=self._bucket(await self.crud.chunk_times_since(since=since), dates),
            turns=self._bucket(await self.crud.turn_times_since(since=since), dates),
        )

        return KbHomeStatsOutSchema(
            generated_at=datetime.now(UTC),
            days=days,
            publication_total=total,
            publication_active=active,
            publication_inactive=inactive,
            publication_deleted=deleted,
            chunk_total=await self.crud.chunk_total(),
            parse_job_total=sum(parse_counts.values()),
            parse_queued=parse_counts.get(PARSE_QUEUED, 0),
            parse_running=parse_counts.get(PARSE_RUNNING, 0),
            parse_succeeded=parse_counts.get(PARSE_SUCCEEDED, 0),
            parse_failed=parse_counts.get(PARSE_FAILED, 0),
            session_total=await self.crud.session_total(),
            turn_total=chat.turns,
            no_evidence_turns=chat.no_evidence_turns,
            failed_turns=chat.failed_turns,
            no_evidence_rate=round(chat.no_evidence_turns / chat.turns, 4) if chat.turns else 0.0,
            avg_total_ms=chat.avg_total_ms,
            dup_pending=await self.crud.dup_pending(),
            pending_publications=await self.crud.pending_publications(),
            trend=trend,
            categories=await self._categories(total),
            parse_steps=await self._parse_steps(since),
            recent_publications=await self._recent_publications(),
            recent_chats=await self._recent_chats(),
        )

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # 私有
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _categories(self, publication_total: int) -> list[KbHomeCategoryOutSchema]:
        """Top N 分类 + 「其他」尾巴。

        Args:
            publication_total: 未删除发布单元总数（分类合计的基准，含「未分类」）。
        """
        top = await self.crud.category_counts(limit=CATEGORY_LIMIT)
        categories = [KbHomeCategoryOutSchema(name=name, value=count) for name, count in top]
        rest = publication_total - sum(count for _, count in top)
        if rest > 0:
            categories.append(KbHomeCategoryOutSchema(name=OTHER_CATEGORY, value=rest))
        return categories

    async def _parse_steps(self, since: datetime) -> list[KbHomeParseStepOutSchema]:
        """按流水线口径排好序的步骤平均耗时；没有样本的步骤不占位。

        Args:
            since: 统计窗口起点（UTC instant）。
        """
        averages = await self.crud.parse_step_averages(since=since)
        return [
            KbHomeParseStepOutSchema(step=step, avg_ms=averages[step])
            for step in PARSE_STEPS
            if step in averages
        ]

    async def _recent_publications(self) -> list[KbHomeRecentPublicationOutSchema]:
        """最近发布的几行（页面只读，不提供跳转详情所需的 ID）。"""
        rows = await self.crud.recent_publications(limit=RECENT_LIMIT)
        return [
            KbHomeRecentPublicationOutSchema(
                title=row.title,
                resource_type=row.resource_type,
                status=row.status,
                created_time=row.created_time,
            )
            for row in rows
        ]

    async def _recent_chats(self) -> list[KbHomeRecentChatOutSchema]:
        """最近活跃会话 + 每条的轮数与最近一轮证据数。

        没有指标行的会话（问答写指标失败只告警）保留在列表里，轮数与证据记 0，
        与「会话记录」页允许「有消息、无指标」的口径一致。
        """
        sessions = await self.crud.recent_sessions(limit=RECENT_LIMIT)
        facts = await self.crud.session_turn_facts([session.uuid for session in sessions])
        return [
            KbHomeRecentChatOutSchema(
                session_id=session.uuid,
                title=session.title,
                turns=facts.get(session.uuid, (0, 0))[0],
                evidence=facts.get(session.uuid, (0, 0))[1],
                last_active_at=session.last_active_at or session.updated_time,
            )
            for session in sessions
        ]

    @staticmethod
    def _bucket(times: Sequence[datetime], days: Sequence[date]) -> list[int]:
        """按业务时区日期把时间戳分到 ``days`` 的桶里，返回与 ``days`` 等长的计数。

        Args:
            times: 库里的 UTC instant 列表（SQL 只负责按范围过滤）。
            days: 从早到晚连续的业务日期，是桶的顺序依据。
        """
        positions = {day: index for index, day in enumerate(days)}
        counts = [0] * len(days)
        for moment in times:
            position = positions.get(to_app_datetime(moment).date())
            if position is not None:
                counts[position] += 1
        return counts
