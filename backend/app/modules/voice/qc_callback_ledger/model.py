"""语音质检出站回调台账模型（表 ``sbp_ai_voice_qc_callback_ledger``）：一 job 多 attempt。

不复用 ``sbp_ai_system_request_log``：通用请求日志是「一次调用一行」，本表承载任务级重试语义
（重试判据、超限转 qc02 补偿的入口）。
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

CALLBACK_STATUS_RUNNING = "running"
CALLBACK_STATUS_SUCCEEDED = "succeeded"
CALLBACK_STATUS_FAILED = "failed"
CALLBACK_STATUS_EXHAUSTED = "exhausted"
VOICE_QC_CALLBACK_STATUSES: tuple[str, ...] = (
    CALLBACK_STATUS_RUNNING,
    CALLBACK_STATUS_SUCCEEDED,
    CALLBACK_STATUS_FAILED,
    CALLBACK_STATUS_EXHAUSTED,
)

CALLBACK_KIND_ACCEPTED = "accepted"
CALLBACK_KIND_RUNNING = "running"
CALLBACK_KIND_SUCCEEDED = "succeeded"
CALLBACK_KIND_FAILED = "failed"
CALLBACK_KIND_PARTIAL = "partial"
VOICE_QC_CALLBACK_KINDS: tuple[str, ...] = (
    CALLBACK_KIND_ACCEPTED,
    CALLBACK_KIND_RUNNING,
    CALLBACK_KIND_SUCCEEDED,
    CALLBACK_KIND_FAILED,
    CALLBACK_KIND_PARTIAL,
)


class VoiceQcCallbackLedgerModel(ModelMixin):
    """出站回调台账（表 sbp_ai_voice_qc_callback_ledger）：每次回调尝试一行。"""

    __tablename__: str = "sbp_ai_voice_qc_callback_ledger"
    __table_args__: tuple = (
        UniqueConstraint("job_id", "attempt", name="uq_sbp_ai_voice_qc_callback_ledger_job_attempt"),
        Index("ix_sbp_ai_voice_qc_callback_ledger_status", "status"),
        Index("ix_sbp_ai_voice_qc_callback_ledger_started", "started_time"),
        CheckConstraint(
            "status IN ('running','succeeded','failed','exhausted')",
            name="ck_sbp_ai_voice_qc_callback_ledger_status",
        ),
        CheckConstraint(
            "callback_kind IN ('accepted','running','succeeded','failed','partial')",
            name="ck_sbp_ai_voice_qc_callback_ledger_kind",
        ),
        {"comment": "语音质检出站回调台账（任务级重试视图）"},
    )

    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_job.job_id")
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="每 job 全局递增的回调尝试序号（accepted/running/终态/重试）"
    )
    callback_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="accepted/running/succeeded/failed/partial"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        default=CALLBACK_STATUS_RUNNING,
        server_default=text("'running'"),
        nullable=False,
        comment="running/succeeded/failed/exhausted",
    )
    target_url: Mapped[str] = mapped_column(
        String(512), nullable=False, comment="本次尝试目标 URL（快照自 qc_job.callback_url）"
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        comment="实际发送的 body 内容（含 result 主体）",
    )
    response_code: Mapped[int | None] = mapped_column(
        Integer, default=None, nullable=True, comment="GSI 返回的 HTTP 状态码"
    )
    response_body: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="GSI 返回的 JSON（可解析时）"
    )
    response_text: Mapped[str | None] = mapped_column(
        Text, default=None, nullable=True, comment="GSI 返回的原文（非 JSON 时）"
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, default=None, nullable=True, comment="客户端侧异常（超时、连接失败等）"
    )
    started_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=text("now()"),
        nullable=False,
        comment="开始时间",
    )
    finished_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True, comment="结束时间"
    )
