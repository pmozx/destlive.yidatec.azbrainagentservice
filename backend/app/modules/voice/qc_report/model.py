"""单通报告模型（表 ``sbp_ai_voice_qc_report``）：管理台四层报告体系的「单通」层。"""

from typing import Any

from sqlalchemy import Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin


class VoiceQcReportModel(ModelMixin):
    """单通报告（表 sbp_ai_voice_qc_report）：与 ``qc_result`` 的冗余是刻意的。

    ``qc_result`` 跟 v3 契约形状走（回调主体），本表跟管理台展示形状走；两者演进解耦，不合并。
    """

    __tablename__: str = "sbp_ai_voice_qc_report"
    __table_args__: tuple = (
        UniqueConstraint("job_id", name="uq_sbp_ai_voice_qc_report_job_id"),
        UniqueConstraint("report_id", name="uq_sbp_ai_voice_qc_report_report_id"),
        Index("ix_sbp_ai_voice_qc_report_interaction_id", "interaction_id"),
        Index("ix_sbp_ai_voice_qc_report_team_created", "bus_team_id", "created_time"),
        {"comment": "语音质检单通报告（管理台展示形状）"},
    )

    job_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_job.job_id（1:1）")
    report_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="契约 report_id")
    result_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联 qc_result.result_id（冗余）")
    interaction_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="冗余自 qc_job，便于按主业务标识查")
    bus_team_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="冗余自 qc_job，管理台按团队筛选")
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
        comment="完整 Report 对象（work_order / call_record / summary / scoring 等）",
    )
    rendered_html: Mapped[str | None] = mapped_column(
        Text, default=None, nullable=True, comment="可选：预渲染 HTML（管理台直查用）"
    )
