"""智能体配置的出入参模型。

四条口径：

1. **``agent_key`` 是业务引用点**：问答链按它取装配好的图，键重复等于随机挑一行，所以
   唯一性必须由接口先用可读文案挡住（数据库唯一索引只兜并发）；
2. **只停用不硬删**：一行配置是排障凭据（哪套「模型 + 提示词」在什么时候被停过），删掉就
   查不到了；停用行不参与装配，效果与删除等价；
3. **默认行是同域单例**：``is_default`` 由服务层清理其它行；停用的行不允许带默认标记，
   否则会出现「停用了却还是默认」的矛盾状态；
4. **``tools_json`` / ``middleware_json`` 只出参**：工具与中间件注册表当前为空，页面自由
   编辑只会造出「保存成功、装配失败」的配置；等注册表有内容后再开写入。
"""

from pydantic import BaseModel, Field, field_validator

from app.core.base_schema import BaseQueryParam, BaseSchema
from app.core.query import q_field

from .model import FOLLOW_PUBLISHED_VERSION


class SystemAgentConfigCreateSchema(BaseModel):
    """新增一套智能体配置（模型 + 提示词 + 默认标记）。"""

    agent_key: str = Field(..., min_length=1, max_length=128, description="智能体调用键（唯一，业务引用它）")
    agent_name: str = Field(default="", max_length=128, description="展示名称（页面与日志用）")
    model_config_key: str = Field(..., min_length=1, max_length=128, description="引用的对话模型标识")
    prompt_template_name: str = Field(..., min_length=1, max_length=100, description="引用的提示词模板名")
    prompt_template_version: int = Field(
        default=FOLLOW_PUBLISHED_VERSION,
        ge=0,
        description="钉选的模板版本；0 = 跟随发布版（active 中版本最大者）",
    )
    description: str = Field(default="", max_length=512, description="适用场景说明")
    enabled: bool = Field(default=True, description="是否启用（停用行不参与装配，记录保留）")
    is_default: bool = Field(default=False, description="是否默认智能体（同域唯一）")
    sort: int = Field(default=0, description="排序号，小的在前")

    @field_validator("agent_key", "model_config_key", "prompt_template_name", "agent_name", "description")
    @classmethod
    def strip_text(cls, value: str) -> str:
        """两端空白一律清掉：粘贴来的键带空格时，装配期查模板会「找不到」，很难定位。

        Args:
            value: 待清理的字段原文。
        """
        return value.strip()

    @field_validator("agent_key", "model_config_key", "prompt_template_name")
    @classmethod
    def check_required_text(cls, value: str) -> str:
        """三个引用字段不允许空白：它们决定装配时取哪一行、哪套话术。

        Args:
            value: 清理过两端的字段值。
        """
        if not value:
            raise ValueError("智能体调用键、模型标识与模板名都不能为空白")
        return value


class SystemAgentConfigUpdateSchema(BaseModel):
    """更新智能体配置（只动传入的字段；停用默认行时 ``is_default`` 必须显式传 false）。"""

    agent_key: str | None = Field(default=None, min_length=1, max_length=128, description="智能体调用键（唯一）")
    agent_name: str | None = Field(default=None, max_length=128, description="展示名称")
    model_config_key: str | None = Field(default=None, min_length=1, max_length=128, description="引用的对话模型标识")
    prompt_template_name: str | None = Field(default=None, min_length=1, max_length=100, description="引用的提示词模板名")
    prompt_template_version: int | None = Field(default=None, ge=0, description="钉选的模板版本；0 = 跟随发布版")
    description: str | None = Field(default=None, max_length=512, description="适用场景说明")
    enabled: bool | None = Field(default=None, description="是否启用")
    is_default: bool | None = Field(default=None, description="是否默认智能体（同域唯一）")
    sort: int | None = Field(default=None, description="排序号")

    @field_validator("agent_key", "model_config_key", "prompt_template_name", "agent_name", "description")
    @classmethod
    def strip_text(cls, value: str | None) -> str | None:
        """更新时同样清两端；没传的字段保持 ``None``（不参与更新）。

        Args:
            value: 请求里带的字段值，可为空。
        """
        return value.strip() if value is not None else None


class SystemAgentConfigOutSchema(BaseSchema):
    """列表/详情出参：工具与中间件清单只读回显（见模块 docstring 第 4 条）。"""

    agent_key: str = Field(..., description="智能体调用键")
    agent_name: str = Field(default="", description="展示名称")
    model_config_key: str = Field(..., description="引用的对话模型标识")
    prompt_template_name: str = Field(..., description="引用的提示词模板名")
    prompt_template_version: int = Field(default=FOLLOW_PUBLISHED_VERSION, description="钉选的模板版本；0 = 跟随发布版")
    tools_json: list[str] = Field(default_factory=list, description="工具清单（只读，注册表为空）")
    middleware_json: list[str] = Field(default_factory=list, description="附加中间件清单（只读）")
    description: str = Field(default="", description="适用场景说明")
    enabled: bool = Field(default=True, description="是否启用")
    is_default: bool = Field(default=False, description="是否默认智能体")
    sort: int = Field(default=0, description="排序号")


class SystemAgentConfigQueryParam(BaseQueryParam):
    """列表筛选参数（``q`` 决定 CRUD 层的比较方式）。"""

    agent_key: str | None = q_field("like", max_length=128, description="智能体调用键（模糊）")
    agent_name: str | None = q_field("like", max_length=128, description="展示名称（模糊）")
    model_config_key: str | None = q_field("like", max_length=128, description="引用的模型标识（模糊）")
    prompt_template_name: str | None = q_field("like", max_length=100, description="引用的模板名（模糊）")
    enabled: bool | None = q_field("eq", description="是否启用")


__all__ = [
    "SystemAgentConfigCreateSchema",
    "SystemAgentConfigOutSchema",
    "SystemAgentConfigQueryParam",
    "SystemAgentConfigUpdateSchema",
]
