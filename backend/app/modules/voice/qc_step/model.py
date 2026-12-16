"""语音质检步骤台账模型（表 ``sbp_ai_voice_qc_step``）：一次执行、一步一行。

对齐 ``sbp_ai_kb_parse_step``：``attempt`` 是乐观锁，同一次尝试内一个 step 只有一行；
``output`` 只存续跑投影（不含正文），看门狗按 ``status='running'`` 的部分索引扫超时。
步骤状态常量与「已走完」集合收在 ``core.step_ledger``，本文件只声明 voice 域步骤表与表结构。
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin
from app.core.step_ledger import STEP_FAILED, STEP_RUNNING, STEP_SKIPPED, STEP_SUCCEEDED

VOICE_QC_STEP_STATUSES: tuple[str, ...] = (STEP_RUNNING, STEP_SUCCEEDED, STEP_FAILED, STEP_SKIPPED)

#: 首版八步（顺序即执行顺序）；``judge_rules`` 是逐规则判定的合集，不按 rule_id 拆行
STEP_FETCH_RECORDING = "fetch_recording"
STEP_ASR = "asr"
STEP_GET_RULE_CATALOG = "get_rule_catalog"
STEP_SELECT_RELEASE = "select_release"
STEP_JUDGE_RULES = "judge_rules"
STEP_AGGREGATE = "aggregate"
STEP_BUILD_REPORT = "build_report"
STEP_DISPATCH_CALLBACK = "dispatch_callback"
VOICE_QC_STEPS: tuple[str, ...] = (
    STEP_FETCH_RECORDING,
    STEP_ASR,
    STEP_GET_RULE_CATALOG,
    STEP_SELECT_RELEASE,
    STEP_JUDGE_RULES,
    STEP_AGGREGATE,
    STEP_BUILD_REPORT,
    STEP_DISPATCH_CALLBACK,
)

#: 失败即中断任务的步骤；``fetch_recording`` / ``asr`` 缺录音走 skip 不抛，不影响
FATAL_STEPS: frozenset[str] = frozenset(
    {STEP_FETCH_RECORDING, STEP_ASR, STEP_GET_RULE_CATALOG, STEP_SELECT_RELEASE, STEP_JUDGE_RULES}
)


class VoiceQcStepModel(ModelMixin):
    """步骤台账（表 sbp_ai_voice_qc_step）：不映射对外接口，供 qc_job service 消费。"""

    __tablename__: str = "sbp_ai_voice_qc_step"
    __table_args__: tuple = (
        UniqueConstraint(
            "job_id",
            "attempt",
            "step",
            name="uq_sbp_ai_voice_qc_step_job_attempt_step",
        ),
        Index("ix_sbp_ai_voice_qc_step_job_attempt_seq", "job_id", "attempt", "seq"),
        Index(
            "ix_sbp_ai_voice_qc_step_running_started",
            "started_time",
            postgresql_where=text("status = 'running'"),
        ),
        CheckConstraint(
            "status IN ('running','succeeded','failed','skipped')",
            name="ck_sbp_ai_voice_qc_step_status",
        ),
        CheckConstraint(
            "step IN ("
            "'fetch_recording','asr','get_rule_catalog','select_release',"
            "'judge_rules','aggregate','build_report','dispatch_callback'"
            ")",
            name="ck_sbp_ai_voice_qc_step_step",
        ),
        {"comment": "语音质检步骤台账（一次执行一步一行，含续跑快照）"},
    )

    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_job.job_id")
    attempt: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False, comment="与 qc_job.attempt 一致"
    )
    step: Mapped[str] = mapped_column(String(32), nullable=False, comment="八步枚举之一")
    status: Mapped[str] = mapped_column(
        String(16),
        default=STEP_RUNNING,
        server_default=text("'running'"),
        nullable=False,
        comment="running/succeeded/failed/skipped",
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False, comment="步骤序号（顺序扫描用）")
    output: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, default=None, nullable=True, comment="续跑快照（本步产出投影，不含正文）"
    )
    error_code: Mapped[str | None] = mapped_column(String(48), default=None, nullable=True, comment="步骤级失败码")
    error_message: Mapped[str | None] = mapped_column(Text, default=None, nullable=True, comment="步骤级失败原因")
    started_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=True, comment="开始时间"
    )
    finished_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True, comment="结束时间（running 为空）"
    )
