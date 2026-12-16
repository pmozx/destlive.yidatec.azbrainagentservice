"""回调台账（表 ``sbp_ai_voice_qc_callback_ledger``）的入库 / 更新 / 出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class VoiceQcCallbackLedgerCreateSchema(BaseModel):
    """登记一次回调尝试开始。"""

    job_id: str = Field(description="关联 qc_job.job_id")
    attempt: int = Field(description="回调尝试序号（每 job 全局递增）")
    callback_kind: str = Field(description="回调对应的任务态")
    target_url: str = Field(description="本次尝试目标 URL")
    request_payload: dict[str, Any] = Field(default_factory=dict, description="实际发送的 body 内容")


class VoiceQcCallbackLedgerUpdateSchema(BaseModel):
    """一次回调尝试结束时的回执投影。"""

    status: str | None = Field(default=None, description="running/succeeded/failed/exhausted")
    response_code: int | None = Field(default=None, description="GSI 返回的 HTTP 状态码")
    response_body: dict[str, Any] | None = Field(default=None, description="GSI 返回的 JSON")
    response_text: str | None = Field(default=None, description="GSI 返回的原文")
    error_message: str | None = Field(default=None, description="客户端侧异常")
    finished_time: DateTimeStr | None = Field(default=None, description="结束时间")


class VoiceQcCallbackLedgerOutSchema(BaseModel):
    """一次回调尝试的行投影。"""

    model_config = {"from_attributes": True}

    id: int = Field(description="行 ID")
    job_id: str = Field(description="关联 job_id")
    attempt: int = Field(description="回调尝试次数")
    callback_kind: str = Field(description="回调对应的任务态")
    status: str = Field(description="台账状态")
    target_url: str = Field(description="本次尝试目标 URL")
    response_code: int | None = Field(default=None, description="GSI 返回的 HTTP 状态码")
    error_message: str | None = Field(default=None, description="客户端侧异常")
    started_time: DateTimeStr | None = Field(default=None, description="开始时间")
    finished_time: DateTimeStr | None = Field(default=None, description="结束时间")
