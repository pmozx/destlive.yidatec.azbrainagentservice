"""管理发现（表 ``sbp_ai_voice_finding``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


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
