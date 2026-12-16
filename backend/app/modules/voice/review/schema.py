"""复核申诉（表 ``sbp_ai_voice_review``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.core.base_schema import BaseQueryParam
from app.core.query import q_field
from app.core.validator import DateTimeStr, ensure_non_blank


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

    @field_validator("review_id", "job_id", "result_id", "review_type", "reviewer_id")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        """必填文本不得为空或纯空白。

        Args:
            value: 待校验的文本。

        Returns:
            str: 去掉首尾空白后的文本。
        """
        return ensure_non_blank(value)


class VoiceReviewQueryParam(BaseQueryParam):
    """复核记录列表筛选：任务 / 结果 / 规则 / 类型 / 发起人 / 状态精确匹配。"""

    job_id: str | None = q_field("eq", description="关联 job_id")
    result_id: str | None = q_field("eq", description="关联 result_id")
    rule_id: str | None = q_field("eq", description="规则 ID（NULL = 整单申诉）")
    review_type: str | None = q_field("eq", description="appeal/correction/approve/reject")
    reviewer_id: str | None = q_field("eq", description="发起人")
    status: str | None = q_field("eq", description="pending/approved/rejected")


class VoiceReviewUpdateSchema(BaseModel):
    """复核决定态回写（决定人可与发起人不同）。"""

    status: str | None = Field(default=None, description="pending/approved/rejected")
    corrected_value: dict[str, Any] | None = Field(default=None, description="修正后值")
    reason: str | None = Field(default=None, description="复核说明")
    decided_by: str | None = Field(default=None, description="最终决定人")
    decided_time: DateTimeStr | None = Field(default=None, description="决定时间")

    @field_validator("status", "decided_by")
    @classmethod
    def validate_optional_text(cls, value: str | None) -> str | None:
        """显式传入的状态 / 决定人不得为空白。

        Args:
            value: 待校验的文本；未传时为 ``None``。

        Returns:
            str | None: 未传时原样返回 ``None``，否则返回去掉首尾空白后的文本。
        """
        return ensure_non_blank(value) if value is not None else None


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
