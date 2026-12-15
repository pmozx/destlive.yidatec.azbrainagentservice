"""语音质检任务模型（表 ``sbp_ai_voice_qc_job``）：一次质检任务的权威行。"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

VOICE_QC_JOB_QUEUED = "queued"
VOICE_QC_JOB_RUNNING = "running"
VOICE_QC_JOB_SUCCEEDED = "succeeded"
VOICE_QC_JOB_FAILED = "failed"
VOICE_QC_JOB_PARTIAL = "partial"
VOICE_QC_JOB_STATUSES: tuple[str, ...] = (
    VOICE_QC_JOB_QUEUED,
    VOICE_QC_JOB_RUNNING,
    VOICE_QC_JOB_SUCCEEDED,
    VOICE_QC_JOB_FAILED,
    VOICE_QC_JOB_PARTIAL,
)

#: v3 唯一已知的剔除口径；NULL 表示沿用旧口径，不自行补值
SCORING_POLICY_EXCLUDE_NOT_APPLICABLE = "exclude_not_applicable_v1"


class VoiceQcJobModel(ModelMixin):
    """语音质检任务（表 sbp_ai_voice_qc_job）：qc01 写入、qc02 读取、qc03 回调取终态。"""

    __tablename__: str = "sbp_ai_voice_qc_job"
    __table_args__: tuple = (
        # 业务唯一：同一 job_id 只有一条记录（幂等域 SCOPE_JOB 的 biz_id）
        UniqueConstraint("job_id", name="uq_sbp_ai_voice_qc_job_job_id"),
        # 主业务标识非唯一：同一通电话允许多次重跑（各 job_id 不同）
        Index("ix_sbp_ai_voice_qc_job_interaction_id", "interaction_id"),
        Index("ix_sbp_ai_voice_qc_job_batch_id", "batch_id"),
        Index("ix_sbp_ai_voice_qc_job_status_created_time", "status", "created_time"),
        Index("ix_sbp_ai_voice_qc_job_bus_team_id", "bus_team_id"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','partial')",
            name="ck_sbp_ai_voice_qc_job_status",
        ),
        CheckConstraint(
            "scoring_policy IS NULL OR scoring_policy = 'exclude_not_applicable_v1'",
            name="ck_sbp_ai_voice_qc_job_scoring_policy",
        ),
        {"comment": "语音质检任务（qc01 权威行，job_id 幂等域）"},
    )

    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="业务主键 / 幂等域 biz_id")
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="批次 ID（一次 qc01 一批）")
    result_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="结果 ID（一 job 一 result）")
    interaction_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="主业务标识（允许重跑）")
    call_id: Mapped[str | None] = mapped_column(
        String(64), default=None, nullable=True, comment="关联录音编号，无录音可空"
    )
    bus_team_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="工单业务团队 ID")
    status: Mapped[str] = mapped_column(
        String(16),
        default=VOICE_QC_JOB_QUEUED,
        server_default=text("'queued'"),
        nullable=False,
        comment="queued/running/succeeded/failed/partial",
    )
    attempt: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False, comment="乐观锁轮次（重跑递增）"
    )
    error_code: Mapped[str | None] = mapped_column(
        String(48), default=None, nullable=True, comment="业务失败码（v3 enum）"
    )
    error_message: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="失败说明")
    callback_url: Mapped[str] = mapped_column(String(512), nullable=False, comment="出站回调目标 URL")
    tickets: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
        comment="子工单数组；空数组 = 无子单",
    )
    interaction: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        comment="Interaction 主体（含 close_time，无子单选版基准）",
    )
    assignment_context: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
        comment="团队与规则发布匹配上下文；无子单时仍 1 条",
    )
    recording: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="唯一就绪录音；未找到 ready 为空"
    )
    options: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="任务选项（test_only / scoring_policy 等）"
    )
    transcript: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="转写文本（push 或 ASR 落地）")
    rule_release_id: Mapped[str | None] = mapped_column(
        String(128), default=None, nullable=True, comment="选版结果字符串形式（原样回传 GSI）"
    )
    rule_set_snapshot: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="冻结的规则集快照（一 job 一份）"
    )
    scoring_policy: Mapped[str | None] = mapped_column(
        String(48), default=None, nullable=True, comment="exclude_not_applicable_v1 或 NULL"
    )
    finished_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True, comment="任务终态时间"
    )
