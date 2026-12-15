"""语音质检测定结果模型（表 ``sbp_ai_voice_qc_result``）：与 ``qc_job`` 1:1 的结果主体。"""

from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, Index, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

VOICE_QC_RESULT_SCORED = "scored"
VOICE_QC_RESULT_PARTIAL = "partial"
VOICE_QC_RESULT_NOT_SCORED = "not_scored"
VOICE_QC_RESULT_FAILED = "failed"
VOICE_QC_RESULT_STATUSES: tuple[str, ...] = (
    VOICE_QC_RESULT_SCORED,
    VOICE_QC_RESULT_PARTIAL,
    VOICE_QC_RESULT_NOT_SCORED,
    VOICE_QC_RESULT_FAILED,
)

VOICE_QC_SCORING_SCORED = "scored"
VOICE_QC_SCORING_NOT_SCORED = "not_scored"
VOICE_QC_SCORING_STATUSES: tuple[str, ...] = (VOICE_QC_SCORING_SCORED, VOICE_QC_SCORING_NOT_SCORED)

VOICE_QC_REVIEW_PENDING = "pending"
VOICE_QC_REVIEW_REVIEWED = "reviewed"
VOICE_QC_REVIEW_DISPUTED = "disputed"
VOICE_QC_REVIEW_STATUSES: tuple[str, ...] = (
    VOICE_QC_REVIEW_PENDING,
    VOICE_QC_REVIEW_REVIEWED,
    VOICE_QC_REVIEW_DISPUTED,
)


class VoiceQcResultModel(ModelMixin):
    """判定结果（表 sbp_ai_voice_qc_result）：qc02 完整返回、qc03 回调 payload 主体。"""

    __tablename__: str = "sbp_ai_voice_qc_result"
    __table_args__: tuple = (
        UniqueConstraint("job_id", name="uq_sbp_ai_voice_qc_result_job_id"),
        UniqueConstraint("result_id", name="uq_sbp_ai_voice_qc_result_result_id"),
        Index("ix_sbp_ai_voice_qc_result_review_status", "review_status"),
        Index("ix_sbp_ai_voice_qc_result_final_grade", "final_grade"),
        CheckConstraint(
            "status IN ('scored','partial','not_scored','failed')",
            name="ck_sbp_ai_voice_qc_result_status",
        ),
        CheckConstraint(
            "scoring_status IN ('scored','not_scored')",
            name="ck_sbp_ai_voice_qc_result_scoring_status",
        ),
        # 「无有效评分」的形态钉死：not_scored 时总分必须为 NULL
        CheckConstraint(
            "scoring_status = 'scored' OR total_score IS NULL",
            name="ck_sbp_ai_voice_qc_result_not_scored_shape",
        ),
        CheckConstraint(
            "review_status IN ('pending','reviewed','disputed')",
            name="ck_sbp_ai_voice_qc_result_review_status",
        ),
        {"comment": "语音质检测定结果（1:1 绑 qc_job）"},
    )

    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_job.job_id（1:1）")
    result_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="结果 ID（契约 result_id）")
    status: Mapped[str] = mapped_column(
        String(16),
        default=VOICE_QC_RESULT_SCORED,
        server_default=text("'scored'"),
        nullable=False,
        comment="scored/partial/not_scored/failed",
    )
    scoring_status: Mapped[str] = mapped_column(
        String(16),
        default=VOICE_QC_SCORING_SCORED,
        server_default=text("'scored'"),
        nullable=False,
        comment="scored/not_scored（无有效评分）",
    )
    total_score: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), default=None, nullable=True, comment="总分；无有效评分时为 NULL"
    )
    final_grade: Mapped[str | None] = mapped_column(
        String(16), default=None, nullable=True, comment="优秀/一般/较差/无有效评分"
    )
    rule_results: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
        comment="逐规则结果数组（status: scored/missing/not_applicable）",
    )
    category_results: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
        comment="分类结果数组",
    )
    dimension_scores: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="维度分"
    )
    summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        comment="整单摘要（ai_summary / team_name 等）",
    )
    related_tickets: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="出参里的逐单摘要数组（≠ 入参 tickets）"
    )
    defects: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, default=None, nullable=True, comment="缺陷清单")
    risks: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, default=None, nullable=True, comment="风险标签")
    undetermined: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="未判定清单"
    )
    improvement_advice: Mapped[str | None] = mapped_column(
        Text, default=None, nullable=True, comment="整体建议（无建议返回空字符串而非 NULL）"
    )
    consistency_checks: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="一致性检查数组（仅展示、不参计）"
    )
    review_status: Mapped[str] = mapped_column(
        String(16),
        default=VOICE_QC_REVIEW_PENDING,
        server_default=text("'pending'"),
        nullable=False,
        comment="pending/reviewed/disputed",
    )
