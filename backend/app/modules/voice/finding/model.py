"""管理发现模型（表 ``sbp_ai_voice_finding``）：四层报告体系的「管理层」跨通话发现。"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

FINDING_SCOPE_INTERACTION = "interaction"
FINDING_SCOPE_TEAM = "team"
FINDING_SCOPE_PERIOD = "period"
FINDING_SCOPE_GLOBAL = "global"
FINDING_SCOPES: tuple[str, ...] = (
    FINDING_SCOPE_INTERACTION,
    FINDING_SCOPE_TEAM,
    FINDING_SCOPE_PERIOD,
    FINDING_SCOPE_GLOBAL,
)

FINDING_SEVERITY_HIGH = "high"
FINDING_SEVERITY_MEDIUM = "medium"
FINDING_SEVERITY_LOW = "low"
FINDING_SEVERITIES: tuple[str, ...] = (FINDING_SEVERITY_HIGH, FINDING_SEVERITY_MEDIUM, FINDING_SEVERITY_LOW)

FINDING_STATUS_OPEN = "open"
FINDING_STATUS_IN_PROGRESS = "in_progress"
FINDING_STATUS_RESOLVED = "resolved"
FINDING_STATUS_WONTFIX = "wontfix"
FINDING_STATUSES: tuple[str, ...] = (
    FINDING_STATUS_OPEN,
    FINDING_STATUS_IN_PROGRESS,
    FINDING_STATUS_RESOLVED,
    FINDING_STATUS_WONTFIX,
)


class VoiceFindingModel(ModelMixin):
    """管理发现（表 sbp_ai_voice_finding）：跨通话聚类、趋势、辅导缺口与处理状态。"""

    __tablename__: str = "sbp_ai_voice_finding"
    __table_args__: tuple = (
        UniqueConstraint("finding_id", name="uq_sbp_ai_voice_finding_finding_id"),
        Index("ix_sbp_ai_voice_finding_status_severity", "status", "severity"),
        Index("ix_sbp_ai_voice_finding_type", "type"),
        CheckConstraint("severity IN ('high','medium','low')", name="ck_sbp_ai_voice_finding_severity"),
        CheckConstraint(
            "status IN ('open','in_progress','resolved','wontfix')",
            name="ck_sbp_ai_voice_finding_status",
        ),
        CheckConstraint(
            "scope IN ('interaction','team','period','global')",
            name="ck_sbp_ai_voice_finding_scope",
        ),
        {"comment": "语音质检管理发现（管理层跨通话发现）"},
    )

    finding_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="业务唯一标识")
    scope: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="interaction/team/period/global（发现作用范围）"
    )
    scope_ref: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        comment="范围具体化（team_ids / time_range / job_ids 等）",
    )
    type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="发现类型（violation_cluster / quality_trend / coaching_gap 等）"
    )
    severity: Mapped[str] = mapped_column(String(16), nullable=False, comment="high/medium/low")
    title: Mapped[str] = mapped_column(String(256), nullable=False, comment="一句话摘要")
    description: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="详述")
    evidence: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="证据引用（关联 job_ids / rule_ids 等）"
    )
    suggestion: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="建议动作")
    status: Mapped[str] = mapped_column(
        String(16),
        default=FINDING_STATUS_OPEN,
        server_default=text("'open'"),
        nullable=False,
        comment="open/in_progress/resolved/wontfix",
    )
    owner: Mapped[str | None] = mapped_column(String(64), default=None, nullable=True, comment="责任人")
    resolved_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True, comment="处理完成时间"
    )
