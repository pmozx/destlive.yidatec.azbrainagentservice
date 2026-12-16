"""`/v1/voice/qc` 契约接口的请求 / 响应 Schema（qc01 批量提交 + qc02 状态查询 + qc06 单规则试跑）。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


class QcRuleThresholds(BaseModel):
    """规则配置 thresholds：给出时 improve / pass 两项都必填。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    improve: float = Field(description="需改进起点，默认 60")
    pass_score: float = Field(alias="pass", description="合格起点，默认 70")


class QcRuleConfigPath(BaseModel):
    """custom 规则的字段路径配置（path）。"""

    model_config = ConfigDict(extra="allow")

    channel: str = Field(description="配置渠道")
    target: str = Field(description="配置数据源名称")
    field: list[str] = Field(min_length=1, description="配置字段名列表")


class QcRuleConfigRow(BaseModel):
    """fixed 规则单行对照条件。"""

    model_config = ConfigDict(extra="allow")

    standard_id: int = Field(description="字段对照版本 ID")
    category: str = Field(description="规则分类")
    channel: str = Field(description="渠道")
    target: str = Field(description="数据源")
    field: str = Field(description="准确字段名，缺失不推测")
    judge: Literal["eq", "contains", "not_contains"] = Field(description="判断方式")
    value: str = Field(description="比较值，区分大小写")
    logic: Literal["AND", "OR"] = Field(description="本行与下一行逻辑")


class QcRuleConfigGroup(BaseModel):
    """fixed 规则条件组：rows 至少一行。"""

    model_config = ConfigDict(extra="allow")

    logic: Literal["AND", "OR"] = Field(description="本组与下一组逻辑")
    rows: list[QcRuleConfigRow] = Field(min_length=1, description="行条件列表")


class QcRuleConfig(BaseModel):
    """单条规则配置（RuleConfig）：fixed / custom / ai 按 kind 强制对应分支必填。"""

    model_config = ConfigDict(extra="allow")

    kind: Literal["fixed", "custom", "ai"] = Field(description="规则类型")
    team_id: int = Field(description="规则团队 ID")
    category: str = Field(description="规则分类 ID")
    name: str | None = Field(default=None, description="规则名称")
    scenarios: list[str] = Field(description="适用工单场景")
    path: QcRuleConfigPath | None = Field(default=None, description="custom 必填，字段路径")
    groups: list[QcRuleConfigGroup] | None = Field(default=None, description="fixed 必填，条件组列表")
    content: str | None = Field(default=None, description="custom 必填，自主规则正文")
    prompt: str | None = Field(default=None, description="ai 必填，判断提示词")
    data_scope: list[str] | None = Field(
        default=None, alias="dataScope", description="ai 必填，当前配置的数据范围"
    )
    thresholds: QcRuleThresholds | None = Field(default=None, description="试跑等级起点")

    @model_validator(mode="after")
    def _check_kind_branch(self) -> "QcRuleConfig":
        """按 kind 强制对应分支必填（对齐 OpenAPI oneOf 与 minItems / minLength）。"""
        if self.groups is not None and not self.groups:
            raise ValueError("groups 至少一项")
        if self.content is not None and self.content == "":
            raise ValueError("content 不能为空")
        if self.prompt is not None and self.prompt == "":
            raise ValueError("prompt 不能为空")
        if self.data_scope is not None and not self.data_scope:
            raise ValueError("dataScope 至少一项")
        if self.kind == "fixed":
            if not self.groups:
                raise ValueError("fixed 规则缺少必填配置：groups")
        elif self.kind == "custom":
            if self.path is None or not self.content:
                raise ValueError("custom 规则缺少必填配置：path/content")
        elif self.kind == "ai":
            if not self.data_scope or not self.prompt:
                raise ValueError("ai 规则缺少必填配置：dataScope/prompt")
        return self


class QcRuleTestInteraction(BaseModel):
    """06 主工单快照（RuleTestInteraction）：所列键均提供，源数据缺失为 null。"""

    model_config = ConfigDict(extra="allow")

    id: int = Field(description="主工单记录 ID")
    ticket_id: str = Field(description="Interaction 工单编号，与外层 interaction_id 一致")
    creator_id: str | None = Field(description="创建人账号")
    state: str | None = Field(description="工单状态")
    contact_type: str | None = Field(description="接触渠道")
    create_time: str | None = Field(description="创建时间")
    creator_name: str | None = Field(description="创建人名称")
    short_description: str | None = Field(description="工单主题")
    requestor_id: str | None = Field(description="申请人账号")
    location: str | None = Field(description="地点")
    solution: str | None = Field(description="解决方案")
    owned_by: str | None = Field(description="源工单归属")
    assigned_id: str | None = Field(description="处理人账号")
    work_notes: str | None = Field(description="主工单完整工作备注")
    call_id: str | None = Field(description="主工单关联录音编号")
    bus_team_id: int | None = Field(description="源工单业务团队 ID")


class QcRuleTestTicketDetail(BaseModel):
    """06 子单详情（RuleTestTicketDetail）。"""

    model_config = ConfigDict(extra="allow")

    tickets_detail_id: int = Field(description="子单详情记录 ID")
    tickets_id: int = Field(description="所属子单记录 ID")
    solution_kb_id: str | None = Field(description="解决方案引用知识编号")
    work_notes: str | None = Field(description="完整工作备注")
    description: str | None = Field(description="子单完整描述")
    solution: str | None = Field(description="完整解决方案")
    conversation: str | None = Field(description="源工单会话标识或摘要")
    ext_prop: str | None = Field(description="扩展属性原始文本")
    call_id: str | None = Field(description="子单详情关联录音编号")


class QcRuleTestTicket(BaseModel):
    """06 子单快照（RuleTestTicket）：category_1..4 带下划线，details 为数组。"""

    model_config = ConfigDict(extra="allow")

    id: int = Field(description="关联子单记录 ID")
    ticket_id: str = Field(description="Incident 或 Request 业务编号")
    short_description: str | None = Field(description="子单主题")
    category_1: str | None = Field(description="一级分类")
    category_2: str | None = Field(description="二级分类")
    category_3: str | None = Field(description="三级分类")
    category_4: str | None = Field(description="四级分类")
    location: str | None = Field(description="地点")
    priority: str | None = Field(description="优先级")
    contact_type: str | None = Field(description="接触渠道")
    state: str | None = Field(description="子单状态")
    assignment_group: str | None = Field(description="分配组")
    reopen_count: int | None = Field(description="重开次数")
    reassign_count: int | None = Field(description="转派次数")
    first_contact_resolution: bool | None = Field(description="是否首次联系解决")
    parent_incident: str | None = Field(description="父事件单编号")
    ticket_type: str | None = Field(description="子单类型")
    is_overdue: bool | None = Field(description="是否超时")
    overdue_by: str | None = Field(description="超时责任人")
    requestor_id: str | None = Field(description="申请人账号")
    requestor_name: str | None = Field(description="申请人名称")
    assigned_to: str | None = Field(description="处理人显示名称")
    resolved_duration: int | None = Field(description="解决耗时")
    resolved_by: str | None = Field(description="解决人")
    resolved_time: str | None = Field(description="解决时间")
    owned_by: str | None = Field(description="源工单归属")
    creator_id: str | None = Field(description="创建人账号")
    creator_name: str | None = Field(description="创建人名称")
    create_time: str | None = Field(description="创建时间")
    overdue_time: str | None = Field(description="超时时间")
    closed_by: str | None = Field(description="关单人")
    close_time: str | None = Field(description="关单时间")
    updated_time: str | None = Field(description="更新时间")
    updated_by: str | None = Field(description="更新人")
    assigned_id: str | None = Field(description="处理人账号")
    bus_team_id: int = Field(description="已校验的子单业务团队 ID，与 config.team_id 一致")
    details: list[QcRuleTestTicketDetail] = Field(description="所属子单完整详情，无详情为空数组")


class QcRuleTestRecording(BaseModel):
    """06 录音快照（RuleTestRecording）：status 沿用源值，url 优先级见 Q-14。"""

    model_config = ConfigDict(extra="allow")

    id: int = Field(description="录音记录 ID")
    call_id: str = Field(description="录音编号")
    ticket_id: str | None = Field(description="录音来源工单编号")
    interaction_id: str | None = Field(description="录音关联 Interaction 编号")
    udesk_url: str | None = Field(description="源录音 URL")
    oss_key: str | None = Field(description="录音对象存储路径")
    oss_url: str | None = Field(description="对象存储录音 URL")
    storage_type: str | None = Field(description="存储类型")
    status: str = Field(description="录音状态：pending/downloading/ready/failed/no_recording")
    duration_sec: int | None = Field(description="时长，单位秒")
    size_bytes: int | None = Field(description="文件大小，单位字节")
    agent_name: str | None = Field(description="录音座席名称")
    customer_number: str | None = Field(description="客户号码")
    call_begin_at: str | None = Field(description="源录音开始时间")
    call_end_at: str | None = Field(description="源录音结束时间")
    detail_json: str | None = Field(description="完整源通话详情 JSON 文本")
    error_message: str | None = Field(description="录音处理错误信息")
    retry_count: int = Field(description="录音重试次数")
    next_retry_at: str | None = Field(description="下次重试时间")
    downloaded_at: str | None = Field(description="录音保存完成时间")
    created_at: str = Field(description="录音记录创建时间")
    updated_at: str = Field(description="录音记录更新时间")
    url: str | None = Field(description="可读取录音 URL：优先非空 oss_url，其次 udesk_url")


class QcRuleTestInput(BaseModel):
    """06 试跑输入（RuleTestInput）：不允许额外字段。"""

    model_config = ConfigDict(extra="forbid")

    interaction_id: str = Field(
        min_length=1, description="与外层 interaction_id 及 interaction.ticket_id 完全一致"
    )
    interaction: QcRuleTestInteraction = Field(description="主工单快照")
    tickets: list[QcRuleTestTicket] = Field(description="关联子单，空数组 = 无子单")
    recordings: list[QcRuleTestRecording] = Field(
        max_length=1, description="关联录音，0 或 1 条"
    )

    @field_validator("interaction_id")
    @classmethod
    def _check_non_blank(cls, value: str) -> str:
        """关键标识不得为空或纯空白。"""
        return ensure_non_blank(value)


class QcRuleTestRequest(BaseModel):
    """qc06 单规则试跑请求体（RuleTestRequest）。"""

    model_config = ConfigDict(extra="ignore")

    interaction_id: str = Field(min_length=1, description="当前选择的 Interaction Id")
    config: QcRuleConfig = Field(description="单条规则配置")
    input: QcRuleTestInput = Field(description="工单与录音输入")

    @field_validator("interaction_id")
    @classmethod
    def _check_non_blank(cls, value: str) -> str:
        """关键标识不得为空或纯空白。"""
        return ensure_non_blank(value)

    @model_validator(mode="after")
    def _check_consistent_interaction(self) -> "QcRuleTestRequest":
        """外层 interaction_id、input.interaction_id 与 interaction.ticket_id 必须一致。"""
        if self.interaction_id != self.input.interaction_id:
            raise ValueError("外层 interaction_id 与 input.interaction_id 不一致")
        if self.interaction_id != self.input.interaction.ticket_id:
            raise ValueError("外层 interaction_id 与 input.interaction.ticket_id 不一致")
        return self


class QcEvidence(BaseModel):
    """试跑证据条目（06 只会出现 audio / ticket_field，knowledge 恒不产出）。"""

    source_type: Literal["audio", "ticket_field"] = Field(description="证据来源")
    text: str = Field(description="引用原文事实")
    time_label: str | None = Field(default=None, description="音频时间标签")
    started_at_seconds: int | float | None = Field(default=None, description="开始秒数")
    ended_at_seconds: int | float | None = Field(default=None, description="结束秒数")
    audio_url: str | None = Field(default=None, description="audio 时的录音 URL")
    transcript_text: str | None = Field(default=None, description="audio 时的转写原文")
    field_name: str | None = Field(default=None, description="ticket_field 字段路径")
    field_value: str | None = Field(default=None, description="ticket_field 实际工单值")


class QcRuleTestResult(BaseModel):
    """qc06 四态结果（RuleTestResult）：仅 scored 带 raw_score 与 evidence。"""

    status: Literal["scored", "missing", "failed", "not_applicable"] = Field(description="评分状态")
    raw_score: float | None = Field(
        default=None, ge=0, le=100, description="scored 时必填，返回 0–100 标准分"
    )
    reason: str = Field(description="判断依据")
    evidence: list[QcEvidence] = Field(default_factory=list, description="证据数组")
    is_mock: bool | None = Field(default=None, description="真实 AI 不传或 false")

    @model_validator(mode="after")
    def _check_raw_score_rule(self) -> "QcRuleTestResult":
        """scored 必须带 raw_score；其余三态不带（对齐 OpenAPI oneOf）。"""
        if self.status == "scored" and self.raw_score is None:
            raise ValueError("status=scored 时必须返回 raw_score")
        if self.status != "scored" and self.raw_score is not None:
            raise ValueError("仅 status=scored 允许返回 raw_score")
        return self


class QcRuleTestResponse(BaseModel):
    """qc06 响应外层：`{code, message, data}`。"""

    code: int = Field(default=200, description="业务响应码，成功 200")
    message: str = Field(default="success", description="响应说明")
    data: QcRuleTestResult = Field(description="试跑结果主体")


class QcRuleTestReceipt(BaseModel):
    """qc06 幂等回执落库模型（字段与首次响应 JSON 投影一致，去掉 null 字段）。"""

    code: int = Field(description="业务响应码")
    message: str = Field(description="响应说明")
    data: dict[str, Any] = Field(description="响应 data 段（无 null 字段）")
