"""复核申诉模型（表 ``sbp_ai_voice_review``）：原值保留、发起人与最终决定人分离。"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

REVIEW_TYPE_APPEAL = "appeal"
REVIEW_TYPE_CORRECTION = "correction"
REVIEW_TYPE_APPROVE = "approve"
REVIEW_TYPE_REJECT = "reject"
REVIEW_TYPES: tuple[str, ...] = (
    REVIEW_TYPE_APPEAL,
    REVIEW_TYPE_CORRECTION,
    REVIEW_TYPE_APPROVE,
    REVIEW_TYPE_REJECT,
)

REVIEW_STATUS_PENDING = "pending"
REVIEW_STATUS_APPROVED = "approved"
REVIEW_STATUS_REJECTED = "rejected"
REVIEW_STATUSES: tuple[str, ...] = (REVIEW_STATUS_PENDING, REVIEW_STATUS_APPROVED, REVIEW_STATUS_REJECTED)

REVIEWER_ROLE_AGENT = "agent"
REVIEWER_ROLE_SUPERVISOR = "supervisor"
REVIEWER_ROLE_ADMIN = "admin"
REVIEWER_ROLES: tuple[str, ...] = (REVIEWER_ROLE_AGENT, REVIEWER_ROLE_SUPERVISOR, REVIEWER_ROLE_ADMIN)


class VoiceReviewModel(ModelMixin):
    """复核申诉（表 sbp_ai_voice_review）：座席 / 主管发起，AI 侧记录修正前后与决定态。"""

    __tablename__: str = "sbp_ai_voice_review"
    __table_args__: tuple = (
        UniqueConstraint("review_id", name="uq_sbp_ai_voice_review_review_id"),
        Index("ix_sbp_ai_voice_review_job_id", "job_id"),
        Index("ix_sbp_ai_voice_review_status", "status"),
        Index("ix_sbp_ai_voice_review_reviewer_created", "reviewer_id", "created_time"),
        CheckConstraint(
            "review_type IN ('appeal','correction','approve','reject')",
            name="ck_sbp_ai_voice_review_type",
        ),
        CheckConstraint(
            "status IN ('pending','approved','rejected')",
            name="ck_sbp_ai_voice_review_status",
        ),
        CheckConstraint(
            "reviewer_role IS NULL OR reviewer_role IN ('agent','supervisor','admin')",
            name="ck_sbp_ai_voice_review_role",
        ),
        {"comment": "语音质检复核申诉（原值保留 + 决定人分离）"},
    )

    review_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="业务唯一标识")
    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_job.job_id")
    result_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_result.result_id")
    rule_id: Mapped[str | None] = mapped_column(
        String(64), default=None, nullable=True, comment="单条规则申诉时填写；NULL = 整单申诉"
    )
    review_type: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="appeal/correction/approve/reject"
    )
    reviewer_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="发起人（座席 / 主管）")
    reviewer_role: Mapped[str | None] = mapped_column(
        String(16), default=None, nullable=True, comment="agent/supervisor/admin"
    )
    original_value: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="修正前值（保留不覆盖）"
    )
    corrected_value: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="修正后值"
    )
    reason: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="复核说明")
    status: Mapped[str] = mapped_column(
        String(16),
        default=REVIEW_STATUS_PENDING,
        server_default=text("'pending'"),
        nullable=False,
        comment="pending/approved/rejected",
    )
    decided_by: Mapped[str | None] = mapped_column(
        String(64), default=None, nullable=True, comment="最终决定人（可与发起人不同）"
    )
    decided_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True, comment="决定时间"
    )
