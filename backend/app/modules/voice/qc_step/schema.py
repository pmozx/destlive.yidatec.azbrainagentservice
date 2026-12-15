"""步骤台账（表 ``sbp_ai_voice_qc_step``）的入库 / 更新 / 出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class VoiceQcStepCreateSchema(BaseModel):
    """登记一步开始（status=running）。"""

    job_id: str = Field(description="关联 qc_job.job_id")
    attempt: int = Field(description="执行轮次")
    step: str = Field(description="八步枚举之一")
    seq: int = Field(description="步骤序号")


class VoiceQcStepUpdateSchema(BaseModel):
    """一步结束时回写状态、续跑快照与失败原因。"""

    status: str | None = Field(default=None, description="running/succeeded/failed/skipped")
    output: dict[str, Any] | None = Field(default=None, description="续跑快照")
    error_code: str | None = Field(default=None, description="步骤级失败码")
    error_message: str | None = Field(default=None, description="步骤级失败原因")
    finished_time: DateTimeStr | None = Field(default=None, description="结束时间")


class VoiceQcStepOutSchema(BaseModel):
    """一步台账的行投影（不带续跑快照正文）。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    job_id: str = Field(description="关联 job_id")
    attempt: int = Field(description="执行轮次")
    step: str = Field(description="步骤枚举")
    status: str = Field(description="步骤状态")
    seq: int = Field(description="步骤序号")
    error_code: str | None = Field(default=None, description="步骤级失败码")
    error_message: str | None = Field(default=None, description="步骤级失败原因")
    started_time: DateTimeStr | None = Field(default=None, description="开始时间")
    finished_time: DateTimeStr | None = Field(default=None, description="结束时间")
