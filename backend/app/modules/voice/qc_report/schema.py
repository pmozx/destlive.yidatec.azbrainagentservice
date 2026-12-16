"""单通报告（表 ``sbp_ai_voice_qc_report``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.base_schema import BaseQueryParam
from app.core.query import q_field
from app.core.validator import DateTimeStr


class VoiceQcReportCreateSchema(BaseModel):
    """写入一份单通报告时的入库字段。"""

    job_id: str = Field(description="关联 qc_job.job_id")
    report_id: str = Field(description="报告 ID")
    result_id: str = Field(description="关联 result_id")
    interaction_id: str = Field(description="主业务标识")
    bus_team_id: int = Field(description="工单业务团队 ID")
    payload: dict[str, Any] = Field(default_factory=dict, description="完整 Report 对象")


class VoiceQcReportUpdateSchema(BaseModel):
    """报告展示内容更新（payload / 预渲染 HTML）。"""

    payload: dict[str, Any] | None = Field(default=None, description="完整 Report 对象")
    rendered_html: str | None = Field(default=None, description="预渲染 HTML")


class VoiceQcReportQueryParam(BaseQueryParam):
    """单通报告列表筛选：团队 / 时间范围（继承 created_time）/ 等级 + 关联标识。"""

    bus_team_id: int | None = q_field("eq", description="工单业务团队 ID")
    final_grade: str | None = q_field("eq", description="最终等级（payload.summary.final_grade）")
    interaction_id: str | None = q_field("eq", description="主业务标识")
    job_id: str | None = q_field("eq", description="关联 job_id")
    result_id: str | None = q_field("eq", description="关联 result_id")


class VoiceQcReportListItemOutSchema(BaseModel):
    """单通报告列表项（扁平展示字段，不含完整 payload）。"""

    id: int = Field(description="行 ID")
    job_id: str = Field(description="关联 job_id")
    report_id: str = Field(description="报告 ID")
    result_id: str = Field(description="关联 result_id")
    interaction_id: str = Field(description="主业务标识")
    bus_team_id: int = Field(description="工单业务团队 ID")
    agent_name: str = Field(default="", description="座席姓名")
    team_name: str = Field(default="", description="团队名称")
    work_order_ticket: str | None = Field(default=None, description="主工单号；无子单为 None")
    total_score: float | None = Field(default=None, description="总分；无有效评分为 None")
    final_grade: str = Field(default="", description="最终等级")
    scoring_status: str = Field(default="", description="计分状态 scored/not_scored")
    counts_for_performance: bool = Field(description="是否计入绩效")
    performance_label: str = Field(description="绩效口径文案：计入绩效 / 不计绩效")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")


class VoiceQcReportDetailOutSchema(VoiceQcReportListItemOutSchema):
    """单通报告详情：在列表项字段之上补齐报告展示块。"""

    summary: dict[str, Any] = Field(
        description="整单摘要（无子单时省略 work_order_ticket；无有效评分时 total_score 为 null）"
    )
    scoring: dict[str, Any] = Field(
        description="计分投影（无有效评分时 status=not_scored、total_score / ai_score 为 null）"
    )
    work_order: dict[str, Any] = Field(description="工单摘要（无子单按 Interaction 构造，external_ticket_id=interaction_id）")
    work_order_detail: dict[str, Any] = Field(description="工单明细（无子单只输出 interaction，不输出 primary_ticket）")
    related_tickets: list[dict[str, Any]] = Field(default_factory=list, description="逐关联工单摘要（无子单为空数组）")
    payload: dict[str, Any] = Field(description="qc_report 完整 Report 对象")


class VoiceQcReportOutSchema(BaseModel):
    """一份单通报告的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    job_id: str = Field(description="关联 job_id")
    report_id: str = Field(description="报告 ID")
    result_id: str = Field(description="关联 result_id")
    interaction_id: str = Field(description="主业务标识")
    bus_team_id: int = Field(description="工单业务团队 ID")
    payload: dict[str, Any] = Field(description="完整 Report 对象")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")
