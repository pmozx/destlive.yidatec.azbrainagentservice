"""提示词模板管理端的出入参模型。

三条口径：

1. **版本只增不改**：``create`` 只用来「基于某个名字新增一版」，版本号由服务层按
   ``max(version) + 1`` 分配，正文一旦落库就不再接受原地修改——历史版本是回滚凭据，
   允许改就等于把「回滚」变成「回到某个谁也说不清的中间态」；
2. **占位符必须已声明**：模板里写了 ``{{language}}`` 却不在 ``variables`` 里声明，渲染期
   必然失败（``render_template`` 拒绝静默替换空串），所以在保存前就拦下；
   声明了却没用到的变量不拦，只在预览里提示（多半是删占位符时忘了同步）；
3. **状态只走动作，不走字段**：``draft`` / ``active`` / ``retired`` 分别由 create / publish /
   retire 三个动作决定，不允许在更新里直接改 status——否则「发布」这件事就没有统一的落点。
"""

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.core.base_schema import BaseQueryParam, BaseSchema
from app.core.query import q_field

from .model import STATUS_ACTIVE, STATUS_DRAFT, STATUS_RETIRED

#: 模板归属模块：与 ``sbp_ai_system_prompt_template.module`` 的既有取值一致
TEMPLATE_MODULES: tuple[str, ...] = ("system", "kb", "voice")
#: 模板状态全集（只用于出参与筛选，写入一律走动作）
TEMPLATE_STATUSES: tuple[str, ...] = (STATUS_DRAFT, STATUS_ACTIVE, STATUS_RETIRED)


class SystemPromptTemplateCreateSchema(BaseModel):
    """新增一个模板版本（``version`` 由服务层分配，``status`` 固定为 draft）。"""

    name: str = Field(..., min_length=1, max_length=100, description="模板名（同 name 下版本单调递增）")
    module: str = Field(default="kb", description="所属模块：system / kb / voice")
    template: str = Field(..., min_length=1, description="模板正文（变量占位写作 {{var}}）")
    variables: dict[str, Any] | None = Field(
        default=None, description="变量默认值；值为 null 表示必填（渲染时没有默认值即失败）"
    )
    remark: str | None = Field(default=None, max_length=500, description="变更说明（含改动人）")

    @field_validator("name", "template")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        """名字与正文两端清空：粘贴来的模板常带首尾空白，会让指纹每轮都变。

        Args:
            value: 待清理的字段原文。
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("模板名与正文不能为空白")
        return stripped

    @field_validator("module")
    @classmethod
    def check_module(cls, value: str) -> str:
        """模块是分类维度：拼错一个字母，页面按模块筛就再也找不到它。

        Args:
            value: 请求里的模块名，大小写不敏感。
        """
        normalized = value.strip().lower()
        if normalized not in TEMPLATE_MODULES:
            raise ValueError(f"不支持的模块：{value}（可选：{'/'.join(TEMPLATE_MODULES)}）")
        return normalized

    @field_validator("remark")
    @classmethod
    def strip_remark(cls, value: str | None) -> str | None:
        """变更说明两端清空；清完为空就当没填（库里存 ``None`` 而不是空串）。

        Args:
            value: 请求里的变更说明，可为空。
        """
        stripped = value.strip() if value else ""
        return stripped or None


class SystemPromptTemplateOutSchema(BaseSchema):
    """列表/详情出参：一行就是一个版本。"""

    name: str = Field(..., description="模板名")
    module: str = Field(default="kb", description="所属模块")
    version: int = Field(default=1, description="版本号（同 name 下递增，不复用）")
    template: str = Field(default="", description="模板正文")
    variables: dict[str, Any] | None = Field(default=None, description="变量默认值")
    remark: str | None = Field(default=None, description="变更说明")
    status: str = Field(default=STATUS_DRAFT, description="draft / active / retired")


class SystemPromptTemplateQueryParam(BaseQueryParam):
    """列表筛选参数（``q`` 决定 CRUD 层的比较方式）。"""

    name: str | None = q_field("like", max_length=100, description="模板名（模糊）")
    module: str | None = q_field("eq", max_length=16, description="所属模块")
    status: str | None = q_field("eq", max_length=20, description="状态")


class SystemPromptTemplatePreviewSchema(BaseModel):
    """预览入参：只看正文与变量，不落库、不需要先建版本。"""

    template: str = Field(..., min_length=1, description="模板正文")
    variables: dict[str, Any] | None = Field(default=None, description="变量默认值（null = 必填）")


class SystemPromptTemplatePreviewOutSchema(BaseModel):
    """预览结果：页面据此判断「能不能存、存了装配会不会炸」。"""

    rendered: str = Field(default="", description="按默认值渲染后的正文；有硬错误时为空串")
    undeclared: list[str] = Field(
        default_factory=list, description="正文里出现但 variables 没声明的占位符（保存会被拦下）"
    )
    missing_values: list[str] = Field(
        default_factory=list, description="声明为必填（null）却没有默认值的变量（装配期会失败）"
    )
    unused: list[str] = Field(default_factory=list, description="声明了但正文没用到的变量（只提示）")


class SystemPromptTemplateReferenceOutSchema(BaseModel):
    """一个引用该模板名的智能体；页面用它提示「下线会影响谁」。"""

    agent_key: str = Field(..., description="智能体调用键")
    agent_name: str = Field(default="", description="智能体展示名")
    prompt_template_version: int = Field(default=0, description="钉住的版本；0 = 跟随发布版")
    enabled: bool = Field(default=True, description="是否启用（停用的行不参与装配）")
