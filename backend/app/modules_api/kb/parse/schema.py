"""`#01` / `#02` 的请求与响应 Schema（手册 §六.01 / §六.02 字段逐条对应）。"""

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from app.core.validator import ensure_non_blank


class ParseOptions(BaseModel):
    """`options`：当前 GSI 固定传 ``chunk=true``。"""

    chunk: bool = Field(description="是否生成切片")
    language: str = Field(description="解析语言，与 metadata.language 保持一致")

    @field_validator("language")
    @classmethod
    def _language_required(cls, value: str) -> str:
        return ensure_non_blank(value)


class ParseJobRequest(BaseModel):
    """`#01` 请求正文（手册 §六.01 字段逐条对应）。"""

    model_config = ConfigDict(extra="ignore")

    job_id: str = Field(description="GSI 预先生成的解析任务 ID，也是幂等标识")
    doc_id: str = Field(description="文档 / 本次解析所属业务资源 ID")
    version_id: str = Field(description="业务版本标识（字符串，不按数字比较）")
    file_url: str = Field(description="AI 可直接读取的文件 URL（http/https）")
    file_name: str = Field(description="原始文件名，带扩展名")
    options: ParseOptions
    tenant_id: str = Field(description="租户标识，当前固定 gsi-default")
    resource_type: str = Field(description="document / faq")
    metadata: dict[str, JsonValue] = Field(description="页面已保存的元数据快照（解析上下文）")
    file_id: str | None = Field(default=None, description="GSI 文件标识（仅追踪用）")
    file_size: int | None = Field(default=None, ge=0, description="文件大小（字节）")
    prompt_text: str | None = Field(default=None, description="resource_type=faq 时必填")
    model_key: str | None = Field(default=None, description="resource_type=faq 时必填；字段已废弃，取值不参与模型选择")

    @field_validator("job_id", "doc_id", "version_id", "file_url", "file_name", "tenant_id")
    @classmethod
    def _required_text(cls, value: str) -> str:
        return ensure_non_blank(value)

    @field_validator("prompt_text", "model_key")
    @classmethod
    def _optional_text_not_blank(cls, value: str | None) -> str | None:
        return ensure_non_blank(value) if value is not None else None

    @field_validator("resource_type")
    @classmethod
    def _resource_type_enum(cls, value: str) -> str:
        if value not in ("document", "faq"):
            raise ValueError("resource_type 只支持 document / faq")
        return value

    @model_validator(mode="after")
    def _faq_requires_prompt_and_model(self) -> "ParseJobRequest":
        if self.resource_type == "faq":
            for name in ("prompt_text", "model_key"):
                value = getattr(self, name)
                if not value or not value.strip():
                    raise ValueError(f"resource_type 为 faq 时，{name} 必填且不能仅包含空白字符。")
        return self


class ParseJobReceipt(BaseModel):
    """`#01` 202 受理回执。"""

    job_id: str
    status: str
    message: str


class ParseResultPage(BaseModel):
    """`#02` 页图：GSI 直接打开 ``image_url`` 预览，对象键等内部字段不外泄。"""

    page_no: int = Field(description="页码，从 1 开始")
    width: int = Field(description="预览图宽度（像素）")
    height: int = Field(description="预览图高度（像素）")
    image_url: str = Field(description="对象存储的预签名 GET URL，有效期覆盖编辑预览")


class ParseResultChunk(BaseModel):
    """`#02` 切片：正文与页码定位。

    产物落库时会被后台编辑流程追加 ``edited`` / ``edited_time``（见
    ``app.modules.kb.parse_job.admin_service``），那是审核台账、只在管理端可见；
    本模型显式忽略模型外的键，不让内部台账漏进契约。
    """

    model_config = ConfigDict(extra="ignore")

    seq: int = Field(description="切片顺序，从 1 开始，本次列表内唯一")
    heading: str | None = Field(default=None, description="切片小标题，无则省略")
    content: str = Field(description="完整切片正文；向量由 AI 生成，不返回")
    page_from: int | None = Field(default=None, description="起始页，从 1 开始；无分页内容时省略")
    page_to: int | None = Field(default=None, description="结束页；无分页内容时省略")
    source_type: str | None = Field(default=None, description="内容来源类型，如 text")


class ParseSuggested(BaseModel):
    """`#02` 建议元数据：页面已填值优先，缺失时从正文推导。"""

    title: str | None = Field(default=None, description="建议标题，用户可修改")
    summary: str | None = Field(default=None, description="建议摘要")
    tags: list[str] | None = Field(default=None, description="建议标签")


class ParseJobResult(BaseModel):
    """`#02` 成功态产物；文档与 FAQ 共用同一结构。"""

    file_name: str | None = Field(default=None, description="原始文件名")
    suggested_doc_type: str | None = Field(default=None, description="AI 建议的文档分类，不改变 GSI 业务状态")
    suggested: ParseSuggested | None = Field(default=None, description="AI 建议元数据")
    pages: list[ParseResultPage] = Field(description="页图；无可用页图时为空数组，不伪造图像 URL")
    chunks: list[ParseResultChunk] = Field(description="解析后的切片，不含 embedding 或向量字段")
    warnings: list[str] = Field(default_factory=list, description="非致命告警，无告警返回空数组")


class ParseJobStatus(BaseModel):
    """`#02` 任务快照：成功带 result，失败带 error_code（任务失败 ≠ 请求失败）。"""

    job_id: str
    status: str
    progress: int
    result: ParseJobResult | None = None
    error_code: str | None = None
    error_message: str | None = None

