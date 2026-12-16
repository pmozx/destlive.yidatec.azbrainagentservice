"""`/v1/voice/qc` 契约接口的请求 / 响应 Schema（qc01 批量提交 + qc02 状态查询）。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.validator import ensure_non_blank


class QcTaskInput(BaseModel):
    """qc01 单条任务输入（TaskInput）：只声明顶层字段，嵌套对象原样进 JSONB。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["1.0"] = Field(description="TaskInput 协议版本，固定 1.0")
    job_id: str = Field(description="任务 ID")
    batch_id: str = Field(description="批次 ID")
    result_id: str = Field(description="结果 ID")
    interaction_id: str = Field(description="主业务标识")
    call_id: str | None = Field(default=None, description="录音编号，无录音为空")
    created_at: str = Field(description="任务创建时间（北京时间本地字符串，原样保留，不转列）")
    callback_url: str | None = Field(default=None, description="任务级回调地址")
    bus_team_id: int = Field(description="工单业务团队 ID")
    interaction: dict[str, Any] = Field(default_factory=dict, description="Interaction 主体")
    tickets: list[dict[str, Any]] = Field(default_factory=list, description="子工单数组（空数组 = 无子单）")
    recording: dict[str, Any] | None = Field(default=None, description="唯一就绪录音")
    assignment_context: list[dict[str, Any]] = Field(
        default_factory=list, description="团队与规则发布匹配上下文"
    )
    options: dict[str, Any] = Field(default_factory=dict, description="任务选项")
    scoring_policy: Literal["exclude_not_applicable_v1"] | None = Field(
        default=None, description="剔除口径；缺省为 null（沿用旧口径）"
    )

    @field_validator("job_id", "batch_id", "result_id", "interaction_id")
    @classmethod
    def _check_non_blank(cls, value: str) -> str:
        """关键标识不得为空或纯空白。"""
        return ensure_non_blank(value)


class QcJobRef(BaseModel):
    """qc01 批次中的一条任务引用（JobRef）。"""

    model_config = ConfigDict(extra="ignore")

    job_id: str = Field(description="任务 ID")
    result_id: str = Field(description="结果 ID")
    interaction_id: str = Field(description="主业务标识")
    call_id: str | None = Field(default=None, description="录音编号")
    input: QcTaskInput = Field(description="任务输入主体")

    @field_validator("job_id", "result_id", "interaction_id")
    @classmethod
    def _check_non_blank(cls, value: str) -> str:
        """关键标识不得为空或纯空白。"""
        return ensure_non_blank(value)


class QcBatchRequest(BaseModel):
    """qc01 批量提交请求体（BatchRequest）：jobs 至少一条。"""

    model_config = ConfigDict(extra="ignore")

    batch_id: str = Field(description="批次 ID")
    callback_url: str = Field(description="批次级回调地址")
    jobs: list[QcJobRef] = Field(min_length=1, description="任务列表（至少一条）")

    @field_validator("batch_id")
    @classmethod
    def _check_non_blank(cls, value: str) -> str:
        """批次 ID 不得为空或纯空白。"""
        return ensure_non_blank(value)


class QcJobRejection(BaseModel):
    """qc01 拒收条目：job_id + 固定「码值：中文说明」文案。"""

    job_id: str = Field(description="被拒任务 ID")
    reason: str = Field(description="固定格式：码值：中文说明")


class QcBatchReceiptData(BaseModel):
    """qc01 回执 data 段：accepted + rejected 条数 = 提交任务数。"""

    accepted: int = Field(description="受理条数")
    rejected: list[QcJobRejection] = Field(default_factory=list, description="拒收清单；无拒收为空数组")


class QcBatchReceipt(BaseModel):
    """qc01 响应外层：`{code, message, data}`。"""

    code: int = Field(default=200, description="业务响应码，成功 200")
    message: str = Field(default="success", description="响应说明")
    data: QcBatchReceiptData = Field(description="回执主体")


class QcJobStatusData(BaseModel):
    """qc02 状态查询的 data 段（v3 JobStatus）：result 仅 succeeded、error_* 仅 failed。"""

    job_id: str = Field(description="任务 ID")
    result_id: str | None = Field(default=None, description="结果 ID")
    batch_id: str | None = Field(default=None, description="批次 ID")
    interaction_id: str | None = Field(default=None, description="主业务标识")
    status: str = Field(description="任务状态：queued/accepted/running/succeeded/failed/cancelled")
    progress: int | None = Field(default=None, description="进度百分比（0–100）")
    result: dict[str, Any] | None = Field(default=None, description="终态结果（仅 succeeded）")
    error_code: str | None = Field(default=None, description="失败码（仅 failed）")
    error_message: str | None = Field(default=None, description="失败说明（仅 failed）")


class QcJobStatusResponse(BaseModel):
    """qc02 响应外层：`{code, message, data}`。"""

    code: int = Field(default=200, description="业务响应码，成功 200")
    message: str = Field(default="success", description="响应说明")
    data: QcJobStatusData = Field(description="任务状态主体")


class QcNotFoundResponse(BaseModel):
    """qc02 未知任务的契约业务体（HTTP 仍为 200，不是错误体）。"""

    code: int = Field(default=40401, description="业务响应码：任务不存在")
    message: str = Field(default="任务不存在", description="响应说明")
    data: None = Field(default=None, description="固定为 null")


class QcJobStatusReceipt(BaseModel):
    """qc02 幂等回执落库模型（字段与首次响应 JSON 投影一致）。"""

    code: int = Field(description="业务响应码")
    message: str = Field(description="响应说明")
    data: dict[str, Any] | None = Field(default=None, description="响应 data 段")
