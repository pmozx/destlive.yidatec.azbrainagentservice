"""首页统计的数据层：跨表只读聚合。

首页的数据散在 ``publication`` / ``chunk`` / ``parse_job`` / ``parse_result`` / ``dup_group`` /
``chat_session`` / ``chat_turn_metric`` 七张表里，逐表去调各自的管理端列表接口会把一次刷新拆成
十几个请求，而且筛选口径难保一致。这里集中只读这几张表（写路径一概不碰），由 service 拼装。

两个口径上的取舍：

1. **时间分桶不写进 SQL**：``date_trunc`` / ``timezone()`` 是 PostgreSQL 专属写法，换库后同一段
   代码会静默退化成 UTC 日界（北京时间每天会错开 8 小时）。趋势只取时间列，分桶交给 service
   按业务时区做；限定天数后取回的量可控。
2. **只读最近几条而不是整页**：首页「最近发布单元 / 最近问答」是导航入口，没有分页需求，
   ``limit`` 由 service 固定，不暴露给调用方。
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..chat_metric.model import KbChatTurnMetricModel
from ..chat_session.model import KbChatSessionModel
from ..chat_session.schema import SESSION_DELETED
from ..chunk.model import KbChunkModel
from ..dup_group.model import KbDupGroupModel
from ..parse_job.model import PARSE_SUCCEEDED, KbParseJobModel
from ..parse_job.step import STEP_SUCCEEDED, KbParseStepModel
from ..parse_result.model import KbParseResultModel
from ..publication.model import KbPublicationModel
from ..publication.schema import PUBLICATION_DELETED

#: 空分类的历史行归入这个名字：直接丢弃会让「分类合计 < 知识总量」对不上账
UNCATEGORIZED = "未分类"


class KbHomeStatsCRUD:
    """首页统计的只读数据访问（跨表聚合，不归属任何单表）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def publication_status_counts(self) -> dict[str, int]:
        """按状态统计发布单元行数；调用方自行决定哪些状态进分母。"""
        rows = await self.db.execute(
            select(KbPublicationModel.status, func.count()).group_by(KbPublicationModel.status)
        )
        return {str(status): int(count) for status, count in rows.all()}

    async def chunk_total(self) -> int:
        """知识切片总行数（含已归档：归档切片仍占向量存储）。"""
        return await self._scalar_count(select(func.count()).select_from(KbChunkModel))

    async def parse_status_counts(self) -> dict[str, int]:
        """按状态统计解析任务行数（四态由表级 CheckConstraint 保证）。"""
        rows = await self.db.execute(
            select(KbParseJobModel.status, func.count()).group_by(KbParseJobModel.status)
        )
        return {str(status): int(count) for status, count in rows.all()}

    async def pending_publications(self) -> int:
        """解析成功但尚未写入知识平台的产物数（``parse_result.publication_id`` 为空）。

        只认 ``succeeded`` 的任务：失败与排队中的任务根本没有可发布的产物，
        把它们算进待办，看板上的数字就永远消不掉。
        """
        statement = (
            select(func.count())
            .select_from(KbParseResultModel)
            .join(KbParseJobModel, KbParseJobModel.uuid == KbParseResultModel.job_id)
            .where(
                KbParseResultModel.publication_id.is_(None),
                KbParseJobModel.status == PARSE_SUCCEEDED,
            )
        )
        return await self._scalar_count(statement)

    async def dup_pending(self) -> int:
        """待治理重复分组数（``status=active``）。"""
        statement = (
            select(func.count())
            .select_from(KbDupGroupModel)
            .where(KbDupGroupModel.status == "active")
        )
        return await self._scalar_count(statement)

    async def session_total(self) -> int:
        """未删除的问答会话数（清空过的会话仍是会话）。"""
        statement = (
            select(func.count())
            .select_from(KbChatSessionModel)
            .where(KbChatSessionModel.status != SESSION_DELETED)
        )
        return await self._scalar_count(statement)

    async def category_counts(self, *, limit: int) -> list[tuple[str, int]]:
        """按分类统计未删除发布单元，取数量最多的前 ``limit`` 类。

        Args:
            limit: 返回的分类段数上限；剩下的由 service 汇总成「其他」。
        """
        name = func.coalesce(func.nullif(KbPublicationModel.category, ""), UNCATEGORIZED)
        rows = await self.db.execute(
            select(name, func.count())
            .where(KbPublicationModel.status != PUBLICATION_DELETED)
            .group_by(name)
            .order_by(func.count().desc())
            .limit(limit)
        )
        return [(str(category), int(count)) for category, count in rows.all()]

    async def parse_step_averages(self, *, since: datetime) -> dict[str, int]:
        """按步骤统计成功记录的平均耗时（毫秒），只取 ``since`` 之后开始的步骤。

        Args:
            since: 统计窗口起点（UTC instant，由 service 从业务日期换算）。
        """
        rows = await self.db.execute(
            select(KbParseStepModel.step, func.avg(KbParseStepModel.duration_ms))
            .where(
                KbParseStepModel.status == STEP_SUCCEEDED,
                KbParseStepModel.started_time >= since,
                KbParseStepModel.duration_ms.isnot(None),
            )
            .group_by(KbParseStepModel.step)
        )
        return {str(step): int(round(float(avg))) for step, avg in rows.all() if avg is not None}

    async def publication_times_since(self, *, since: datetime) -> list[datetime]:
        """取 ``since`` 之后创建的发布单元时间戳（趋势分桶用，只读一列）。

        Args:
            since: 统计窗口起点（UTC instant）。
        """
        return await self._timestamps(
            select(KbPublicationModel.created_time).where(KbPublicationModel.created_time >= since)
        )

    async def chunk_times_since(self, *, since: datetime) -> list[datetime]:
        """取 ``since`` 之后创建的切片时间戳（趋势分桶用，只读一列）。

        Args:
            since: 统计窗口起点（UTC instant）。
        """
        return await self._timestamps(
            select(KbChunkModel.created_time).where(KbChunkModel.created_time >= since)
        )

    async def turn_times_since(self, *, since: datetime) -> list[datetime]:
        """取 ``since`` 之后的问答轮次时间戳（指标表口径，趋势分桶用）。

        Args:
            since: 统计窗口起点（UTC instant）。
        """
        return await self._timestamps(
            select(KbChatTurnMetricModel.created_time).where(KbChatTurnMetricModel.created_time >= since)
        )

    async def recent_publications(self, *, limit: int) -> list[KbPublicationModel]:
        """最近创建的未删除发布单元。

        Args:
            limit: 条数上限；首页只展示标题 / 类型 / 状态 / 时间。
        """
        rows = await self.db.execute(
            select(KbPublicationModel)
            .where(KbPublicationModel.status != PUBLICATION_DELETED)
            .order_by(KbPublicationModel.created_time.desc())
            .limit(limit)
        )
        return list(rows.scalars().all())

    async def recent_sessions(self, *, limit: int) -> list[KbChatSessionModel]:
        """最近活跃的未删除会话；没有活跃时间的按创建时间兜底排序。

        Args:
            limit: 条数上限。
        """
        rows = await self.db.execute(
            select(KbChatSessionModel)
            .where(KbChatSessionModel.status != SESSION_DELETED)
            .order_by(KbChatSessionModel.last_active_at.desc().nulls_last(), KbChatSessionModel.created_time.desc())
            .limit(limit)
        )
        return list(rows.scalars().all())

    async def session_turn_facts(self, session_ids: Sequence[str]) -> dict[str, tuple[int, int]]:
        """一次取回这批会话的「轮数 + 最近一轮证据数」，返回 ``session_id → (turns, evidence)``。

        用窗口函数而不是逐会话查询：首页固定 5 行，逐条查就是 10 次往返；指标表也没有
        轮数冗余列，``count`` 只能现算（失败轮只有指标没有助手消息，不能拿消息数代替）。

        Args:
            session_ids: 待统计的会话 ID；空列表直接返回空字典，不发 SQL。
        """
        if not session_ids:
            return {}
        ranked = (
            select(
                KbChatTurnMetricModel.session_id.label("session_id"),
                KbChatTurnMetricModel.evidence_count.label("evidence_count"),
                func.count().over(partition_by=KbChatTurnMetricModel.session_id).label("turns"),
                func.row_number()
                .over(
                    partition_by=KbChatTurnMetricModel.session_id,
                    order_by=KbChatTurnMetricModel.created_time.desc(),
                )
                .label("row_no"),
            )
            .where(KbChatTurnMetricModel.session_id.in_(session_ids))
            .subquery()
        )
        rows = await self.db.execute(
            select(ranked.c.session_id, ranked.c.turns, ranked.c.evidence_count).where(ranked.c.row_no == 1)
        )
        return {
            str(session_id): (int(turns), int(evidence or 0))
            for session_id, turns, evidence in rows.all()
        }

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # 私有
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _scalar_count(self, statement: Select) -> int:
        """执行计数语句并归一成 ``int``（空结果记 0，不返回 ``None``）。"""
        result = await self.db.execute(statement)
        return int(result.scalar() or 0)

    async def _timestamps(self, statement: Select) -> list[datetime]:
        """执行只取一列时间的查询，返回紧凑列表（比取整行省内存）。"""
        result = await self.db.execute(statement)
        return list(result.scalars().all())
