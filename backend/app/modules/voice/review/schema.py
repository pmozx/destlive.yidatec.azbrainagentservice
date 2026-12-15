"""复核申诉（表 ``sbp_ai_voice_review``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class VoiceReviewCreateSchema(BaseModel):
    """发起申诉 / 修正时的入库字段。"""

    review_id: str = Field(description="业务唯一标识")
    job_id: str = Field(description="关联 qc_job.job_id")
    result_id: str = Field(description="关联 qc_result.result_id")
    rule_id: str | None = Field(default=None, description="单条规则申诉时填写；NULL = 整单申诉")
    review_type: str = Field(description="appeal/correction/approve/reject")
    reviewer_id: str = Field(description="发起人")
    reviewer_role: str | None = Field(default=None, description="agent/supervisor/admin")
    original_value: dict[str, Any] | None = Field(default=None, description="修正前值")
    corrected_value: dict[str, Any] | None = Field(default=None, description="修正后值")
    reason: str | None = Field(default=None, description="复核说明")


class VoiceReviewUpdateSchema(BaseModel):
    """复核决定态回写（决定人可与发起人不同）。"""

    status: str | None = Field(default=None, description="pending/approved/rejected")
    corrected_value: dict[str, Any] | None = Field(default=None, description="修正后值")
    reason: str | None = Field(default=None, description="复核说明")
    decided_by: str | None = Field(default=None, description="最终决定人")
    decided_time: DateTimeStr | None = Field(default=None, description="决定时间")


class VoiceReviewOutSchema(BaseModel):
    """一条复核记录的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    review_id: str = Field(description="业务唯一标识")
    job_id: str = Field(description="关联 job_id")
    result_id: str = Field(description="关联 result_id")
    rule_id: str | None = Field(default=None, description="单条规则 ID")
    review_type: str = Field(description="复核类型")
    reviewer_id: str = Field(description="发起人")
    reviewer_role: str | None = Field(default=None, description="发起人角色")
    original_value: dict[str, Any] | None = Field(default=None, description="修正前值")
    corrected_value: dict[str, Any] | None = Field(default=None, description="修正后值")
    reason: str | None = Field(default=None, description="复核说明")
    status: str = Field(description="决定态")
    decided_by: str | None = Field(default=None, description="最终决定人")
    decided_time: DateTimeStr | None = Field(default=None, description="决定时间")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")
