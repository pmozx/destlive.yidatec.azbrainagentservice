"""语音质检测定结果（表 ``sbp_ai_voice_qc_result``）的 CRUD 类型入口与出参 Schema。"""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class VoiceQcResultCreateSchema(BaseModel):
    """写入一条判定结果时的入库字段。"""

    job_id: str = Field(description="关联 qc_job.job_id")
    result_id: str = Field(description="结果 ID")
    rule_results: list[dict[str, Any]] = Field(default_factory=list, description="逐规则结果数组")
    category_results: list[dict[str, Any]] = Field(default_factory=list, description="分类结果数组")
    summary: dict[str, Any] = Field(default_factory=dict, description="整单摘要")
    scoring_status: str = Field(default="scored", description="scored/not_scored")


class VoiceQcResultUpdateSchema(BaseModel):
    """判定结果的后续写入（评分、报告字段与复核态）。"""

    status: str | None = Field(default=None, description="scored/partial/not_scored/failed")
    scoring_status: str | None = Field(default=None, description="scored/not_scored")
    total_score: Decimal | None = Field(default=None, description="总分；无有效评分为 NULL")
    final_grade: str | None = Field(default=None, description="优秀/一般/较差/无有效评分")
    rule_results: list[dict[str, Any]] | None = Field(default=None, description="逐规则结果数组")
    category_results: list[dict[str, Any]] | None = Field(default=None, description="分类结果数组")
    summary: dict[str, Any] | None = Field(default=None, description="整单摘要")
    related_tickets: list[dict[str, Any]] | None = Field(default=None, description="逐单摘要数组")
    improvement_advice: str | None = Field(default=None, description="整体建议")
    review_status: str | None = Field(default=None, description="pending/reviewed/disputed")


class VoiceQcResultOutSchema(BaseModel):
    """一条判定结果的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    job_id: str = Field(description="关联 job_id")
    result_id: str = Field(description="结果 ID")
    status: str = Field(description="结果态")
    scoring_status: str = Field(description="计分态")
    total_score: Decimal | None = Field(default=None, description="总分")
    final_grade: str | None = Field(default=None, description="最终等级")
    rule_results: list[dict[str, Any]] = Field(description="逐规则结果")
    category_results: list[dict[str, Any]] = Field(description="分类结果")
    summary: dict[str, Any] = Field(description="整单摘要")
    review_status: str = Field(description="复核态")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")
