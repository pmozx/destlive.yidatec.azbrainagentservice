"""单通报告（表 ``sbp_ai_voice_qc_report``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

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
