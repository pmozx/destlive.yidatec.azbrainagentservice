"""管理发现（表 ``sbp_ai_voice_finding``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.core.base_schema import BaseQueryParam
from app.core.query import q_field
from app.core.validator import DateTimeStr, ensure_non_blank


class VoiceFindingCreateSchema(BaseModel):
    """登记一条跨通话管理发现时的入库字段。"""

    finding_id: str = Field(description="业务唯一标识")
    scope: str = Field(description="interaction/team/period/global")
    scope_ref: dict[str, Any] = Field(default_factory=dict, description="范围具体化")
    type: str = Field(description="发现类型")
    severity: str = Field(description="high/medium/low")
    title: str = Field(description="一句话摘要")
    description: str | None = Field(default=None, description="详述")
    evidence: dict[str, Any] | None = Field(default=None, description="证据引用")
    suggestion: str | None = Field(default=None, description="建议动作")
    owner: str | None = Field(default=None, description="责任人")

    @field_validator("finding_id", "scope", "type", "severity", "title")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        """必填文本不得为空或纯空白。

        Args:
            value: 待校验的文本。

        Returns:
            str: 去掉首尾空白后的文本。
        """
        return ensure_non_blank(value)


class VoiceFindingQueryParam(BaseQueryParam):
    """管理发现列表筛选：ID / 范围 / 类型 / 严重度 / 状态精确匹配，标题 / 责任人模糊匹配。"""

    finding_id: str | None = q_field("eq", description="业务唯一标识")
    scope: str | None = q_field("eq", description="发现作用范围")
    type: str | None = q_field("eq", description="发现类型")
    severity: str | None = q_field("eq", description="严重程度")
    status: str | None = q_field("eq", description="处理状态")
    title: str | None = q_field("like", description="一句话摘要（模糊）")
    owner: str | None = q_field("like", description="责任人（模糊）")


class VoiceFindingUpdateSchema(BaseModel):
    """管理发现的处理状态跟踪。"""

    severity: str | None = Field(default=None, description="high/medium/low")
    title: str | None = Field(default=None, description="一句话摘要")
    description: str | None = Field(default=None, description="详述")
    evidence: dict[str, Any] | None = Field(default=None, description="证据引用")
    suggestion: str | None = Field(default=None, description="建议动作")
    status: str | None = Field(default=None, description="open/in_progress/resolved/wontfix")
    owner: str | None = Field(default=None, description="责任人")
    resolved_time: DateTimeStr | None = Field(default=None, description="处理完成时间")

    @field_validator("severity", "title", "status")
    @classmethod
    def validate_optional_text(cls, value: str | None) -> str | None:
        """显式传入的文本字段不得为空白。

        Args:
            value: 待校验的文本；未传时为 ``None``。

        Returns:
            str | None: 未传时原样返回 ``None``，否则返回去掉首尾空白后的文本。
        """
        return ensure_non_blank(value) if value is not None else None


class VoiceFindingOutSchema(BaseModel):
    """一条管理发现的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    finding_id: str = Field(description="业务唯一标识")
    scope: str = Field(description="发现作用范围")
    scope_ref: dict[str, Any] = Field(description="范围具体化")
    type: str = Field(description="发现类型")
    severity: str = Field(description="严重程度")
    title: str = Field(description="一句话摘要")
    description: str | None = Field(default=None, description="详述")
    evidence: dict[str, Any] | None = Field(default=None, description="证据引用")
    suggestion: str | None = Field(default=None, description="建议动作")
    status: str = Field(description="处理状态")
    owner: str | None = Field(default=None, description="责任人")
    resolved_time: DateTimeStr | None = Field(default=None, description="处理完成时间")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")
