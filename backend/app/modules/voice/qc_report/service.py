"""单通报告服务：管理台列表筛选（团队 / 时间范围 / 等级）与详情归一化。

详情按展示口径做两处服务端归一化：

1. **无子单**（Q-27）：``work_order`` 按 Interaction 构造且 ``external_ticket_id = interaction_id``，
   ``work_order_detail`` 只输出 ``interaction``（省略 ``primary_ticket``），``related_tickets`` 为空数组、
   ``summary`` 省略 ``work_order_ticket`` 键；
2. **无有效评分**（Q-34）：``total_score`` / ``ai_score`` / ``summary.total_score`` 均为 null，
   ``final_grade`` 记「无有效评分」，详情标「不计绩效」而不是展示 0 分。
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.base_schema import PageResultSchema
from app.core.query import PageRequest, Query
from app.modules.voice.qc_job.rule_scoring import NOT_SCORED_GRADE, is_not_scored

from .crud import VoiceQcReportCRUD
from .model import VoiceQcReportModel
from .schema import (
    VoiceQcReportDetailOutSchema,
    VoiceQcReportListItemOutSchema,
    VoiceQcReportQueryParam,
)

#: 绩效口径文案（页面直接展示，不自行判断）
PERFORMANCE_COUNTED = "计入绩效"
PERFORMANCE_EXCLUDED = "不计绩效"


class VoiceQcReportService:
    """单通报告域服务（管理台列表 / 详情口径见模块 docstring）。"""

    def __init__(self, db: AsyncSession) -> None:
        """绑定会话与单通报告 CRUD。"""
        self.db = db
        self.crud = VoiceQcReportCRUD(db)

    async def page(
        self,
        page: PageRequest,
        search: VoiceQcReportQueryParam | None = None,
    ) -> PageResultSchema[VoiceQcReportListItemOutSchema]:
        """分页查询单通报告，默认按创建时间倒序。

        Args:
            page: 分页与排序请求；没传排序时按创建时间、主键倒序。
            search: 团队 / 时间范围 / 等级 / 关联标识筛选，可叠加。

        Returns:
            PageResultSchema[VoiceQcReportListItemOutSchema]: 扁平行投影分页结果。
        """
        query = Query.of(search)
        # 等级在 JSONB payload.summary.final_grade 里，摘出后走列级 astext 过滤
        query, final_grade = query.take("final_grade")
        raw_filters: list[ColumnElement] = []
        if final_grade:
            raw_filters.append(
                VoiceQcReportModel.payload["summary"]["final_grade"].astext == str(final_grade)
            )
        result = await self.crud.page(
            page.with_default_order([("created_time", "desc"), ("id", "desc")]),
            query=query,
            raw_filters=raw_filters,
        )
        items = [VoiceQcReportListItemOutSchema(**self._normalize(row)) for row in result.items]
        return PageResultSchema[VoiceQcReportListItemOutSchema](
            page_no=result.page_no,
            page_size=result.page_size,
            total=result.total,
            has_next=result.has_next,
            items=items,
        )

    async def detail(self, report_id: str) -> VoiceQcReportDetailOutSchema:
        """单通报告详情（按 Q-27 / Q-34 归一化展示口径）。

        Args:
            report_id: 报告业务 ID。

        Returns:
            VoiceQcReportDetailOutSchema: 归一化后的报告详情。

        Raises:
            CustomException: 报告不存在时 404。
        """
        row = await self.crud.get_or_404(report_id=report_id, msg="单通报告不存在")
        return VoiceQcReportDetailOutSchema(**self._normalize(row))

    @staticmethod
    def _normalize(row: VoiceQcReportModel) -> dict[str, Any]:
        """把一行 qc_report 归一成列表 / 详情共用的展示字段。

        Args:
            row: qc_report 行（payload 为完整 Report 对象）。

        Returns:
            dict[str, Any]: 扁平展示字段 + 归一化后的 summary / scoring / 工单摘要。
        """
        raw_payload = dict(row.payload or {})
        summary = dict(raw_payload.get("summary") or {})
        scoring = dict(raw_payload.get("scoring") or {})
        work_order = dict(raw_payload.get("work_order") or {})
        detail_raw = dict(raw_payload.get("work_order_detail") or {})
        related_raw = list(raw_payload.get("related_tickets") or [])

        agent_name = str(summary.get("agent_name") or work_order.get("agent_name") or "")
        team_name = str(summary.get("team_name") or "")
        channel = str(summary.get("channel") or work_order.get("channel") or "")

        primary = detail_raw.get("primary_ticket")
        has_primary = isinstance(primary, dict) and bool(primary)
        if has_primary:
            work_order_detail: dict[str, Any] = {
                "interaction": dict(detail_raw.get("interaction") or {}),
                "primary_ticket": dict(primary),
            }
            if not work_order:
                work_order = {
                    **dict(primary),
                    "external_ticket_id": primary.get("ticket_id"),
                    "agent_name": agent_name,
                    "channel": channel,
                }
            work_order_ticket = summary.get("work_order_ticket") or primary.get("ticket_id")
            if work_order_ticket is not None:
                summary["work_order_ticket"] = work_order_ticket
            related_tickets = related_raw
        else:
            interaction = dict(detail_raw.get("interaction") or {})
            if not interaction:
                interaction = {
                    key: value
                    for key, value in work_order.items()
                    if key not in ("external_ticket_id", "agent_name", "channel")
                }
            channel = channel or str(interaction.get("contact_type") or "")
            work_order = {
                **interaction,
                "external_ticket_id": row.interaction_id,
                "agent_name": agent_name,
                "channel": channel,
            }
            work_order_detail = {"interaction": interaction}
            related_tickets = []
            summary.pop("work_order_ticket", None)
            work_order_ticket = None

        scoring_status = str(scoring.get("status") or "scored")
        final_grade = str(scoring.get("final_grade") or summary.get("final_grade") or "")
        raw_total = scoring.get("total_score")
        if raw_total is None:
            raw_total = summary.get("total_score")
        total_score = float(raw_total) if raw_total is not None else None
        not_scored = is_not_scored(scoring_status, final_grade)
        if not_scored:
            total_score = None
            final_grade = NOT_SCORED_GRADE
            scoring_status = "not_scored"
            scoring["status"] = scoring_status
            scoring["final_grade"] = final_grade
            scoring["total_score"] = None
            scoring["ai_score"] = None
            summary["final_grade"] = final_grade
            summary["total_score"] = None
        else:
            scoring["status"] = scoring_status
            scoring["final_grade"] = final_grade
            scoring["total_score"] = total_score
            if scoring.get("ai_score") is None:
                scoring["ai_score"] = total_score
            summary["final_grade"] = final_grade
            summary["total_score"] = total_score

        counts_for_performance = total_score is not None and not not_scored
        performance_label = PERFORMANCE_COUNTED if counts_for_performance else PERFORMANCE_EXCLUDED
        return {
            "id": row.id,
            "job_id": row.job_id,
            "report_id": row.report_id,
            "result_id": row.result_id,
            "interaction_id": row.interaction_id,
            "bus_team_id": row.bus_team_id,
            "agent_name": agent_name,
            "team_name": team_name,
            "work_order_ticket": work_order_ticket,
            "total_score": total_score,
            "final_grade": final_grade,
            "scoring_status": scoring_status,
            "counts_for_performance": counts_for_performance,
            "performance_label": performance_label,
            "summary": summary,
            "scoring": scoring,
            "work_order": work_order,
            "work_order_detail": work_order_detail,
            "related_tickets": related_tickets,
            "payload": raw_payload,
            "created_time": row.created_time,
            "updated_time": row.updated_time,
        }
