"""语音质检任务（表 ``sbp_ai_voice_qc_job``）的 CRUD 类型入口与出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class VoiceQcJobCreateSchema(BaseModel):
    """受理一条质检任务时的入库字段；入参数组与嵌套对象原样落 JSONB。"""

    job_id: str = Field(description="业务主键（幂等域 job 的 biz_id）")
    batch_id: str = Field(description="批次 ID")
    result_id: str = Field(description="结果 ID")
    interaction_id: str = Field(description="主业务标识")
    call_id: str | None = Field(default=None, description="录音编号，无录音为空")
    bus_team_id: int = Field(description="工单业务团队 ID")
    callback_url: str = Field(description="出站回调目标 URL")
    tickets: list[dict[str, Any]] = Field(default_factory=list, description="子工单数组（空数组 = 无子单）")
    interaction: dict[str, Any] = Field(default_factory=dict, description="Interaction 主体")
    assignment_context: list[dict[str, Any]] = Field(default_factory=list, description="团队与规则发布匹配上下文")
    recording: dict[str, Any] | None = Field(default=None, description="唯一就绪录音")
    options: dict[str, Any] | None = Field(default=None, description="任务选项")
    transcript: str | None = Field(default=None, description="转写文本")
    scoring_policy: str | None = Field(default=None, description="剔除口径；缺省沿用旧口径")


class VoiceQcJobUpdateSchema(BaseModel):
    """任务状态机与选版结果的更新（只更新实际传入的字段）。"""

    status: str | None = Field(default=None, description="queued/running/succeeded/failed/partial")
    attempt: int | None = Field(default=None, description="乐观锁轮次")
    error_code: str | None = Field(default=None, description="业务失败码")
    error_message: str | None = Field(default=None, description="失败说明")
    transcript: str | None = Field(default=None, description="转写文本")
    rule_release_id: str | None = Field(default=None, description="选版结果字符串")
    rule_set_snapshot: dict[str, Any] | None = Field(default=None, description="冻结的规则集快照")
    finished_time: DateTimeStr | None = Field(default=None, description="任务终态时间")


class VoiceQcJobOutSchema(BaseModel):
    """一条质检任务的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    job_id: str = Field(description="业务主键")
    batch_id: str = Field(description="批次 ID")
    result_id: str = Field(description="结果 ID")
    interaction_id: str = Field(description="主业务标识")
    call_id: str | None = Field(default=None, description="录音编号")
    bus_team_id: int = Field(description="工单业务团队 ID")
    status: str = Field(description="任务状态")
    attempt: int = Field(description="乐观锁轮次")
    error_code: str | None = Field(default=None, description="业务失败码")
    error_message: str | None = Field(default=None, description="失败说明")
    callback_url: str = Field(description="出站回调目标 URL")
    rule_release_id: str | None = Field(default=None, description="选版结果字符串")
    scoring_policy: str | None = Field(default=None, description="剔除口径")
    finished_time: DateTimeStr | None = Field(default=None, description="任务终态时间")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")
    updated_time: DateTimeStr | None = Field(default=None, description="更新时间")
