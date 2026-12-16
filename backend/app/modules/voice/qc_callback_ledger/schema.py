"""回调台账（表 ``sbp_ai_voice_qc_callback_ledger``）的入库 / 更新 / 出参 Schema。"""

from typing import Any

from pydantic import BaseModel, Field

from app.core.base_schema import BaseQueryParam
from app.core.query import q_field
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


class VoiceQcCallbackLedgerQueryParam(BaseQueryParam):
    """回调台账列表筛选：任务 / 回调类型 / 台账状态精确匹配，目标 URL 模糊匹配，开始时间范围筛选。"""

    job_id: str | None = q_field("eq", description="关联 job_id")
    callback_kind: str | None = q_field("eq", description="回调类型")
    status: str | None = q_field("eq", description="台账状态")
    target_url: str | None = q_field("like", description="目标 URL（模糊）")
    started_time: list[DateTimeStr] | None = Field(
        default=None, description="开始时间范围（北京时间闭区间）"
    )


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
    created_time: DateTimeStr | None = Field(default=None, description="创建时间")


class VoiceQcCallbackLedgerDetailOutSchema(VoiceQcCallbackLedgerOutSchema):
    """单次回调尝试详情：在行投影之上补齐请求体、响应原文与同 job 全部 attempt 序列。"""

    request_payload: dict[str, Any] = Field(default_factory=dict, description="实际发送的 body 内容")
    response_body: dict[str, Any] | None = Field(default=None, description="GSI 返回的 JSON（可解析时）")
    response_text: str | None = Field(default=None, description="GSI 返回的原文（非 JSON 时）")
    attempts: list[VoiceQcCallbackLedgerOutSchema] = Field(
        default_factory=list, description="同一 job_id 的全部回调尝试（按 attempt 升序）"
    )
