"""智能体配置模型（表 ``sbp_ai_system_agent_config``）：一行就是「模型 + 提示词 + 工具」。

为什么需要这张表：模型配置回答「用哪个模型」，提示词模板回答「用什么话术」，但「哪套模型配哪套
话术、要不要挂工具、默认用哪一个」此前只写死在问答服务里。把这一层做成配置行之后，切换模型或
换提示词是改一行数据 + 一次重载，而不是改代码发版。

列的口径：

- ``agent_key``：系统内的调用键，与 ``model_config_key`` 同一风格（业务引用它，不引用记录 id）；
- ``model_config_key``：指向 ``sbp_ai_system_model_config`` 的对话行；装配期按它取已装配模型；
- ``prompt_template_name`` + ``prompt_template_version``：版本 0 表示跟随发布版（同一 name 下
  ``status=active`` 且版本最大者），大于 0 表示钉死某个版本——回滚时改回发布版只需把版本改回 0；
- ``tools_json`` / ``middleware_json``：按名字解析的工具与中间件清单；当前注册表为空（工具接入点
  预留），写了未注册的名字会在装配期得到可读失败，而不是静默忽略；
- ``is_default``：同一域只应有一行为真，由服务层保证（与模型配置同一约定）。

归属 system 域的理由与 ``sbp_ai_system_model_config`` 相同：它是基座能力，不属于任何单个业务域。
"""

from sqlalchemy import Boolean, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base_model import ModelMixin

#: 模板版本取 0 表示「跟随发布版」：发布新版本后装配自动跟上，不需要同步改这一行
FOLLOW_PUBLISHED_VERSION = 0


class SystemAgentConfigModel(ModelMixin):
    """智能体配置（调用键 + 模型 + 提示词 + 工具 + 默认标记）。"""

    __tablename__: str = "sbp_ai_system_agent_config"
    __table_args__: tuple = (
        # 调用键是业务引用点（问答链按它取智能体），并发建两行同键必须由数据库挡住
        Index("uq_sbp_ai_system_agent_config_agent_key", "agent_key", unique=True),
        Index("ix_sbp_ai_system_agent_config_enabled", "enabled"),
        {"comment": "智能体配置表（一行 = 一套模型 + 提示词 + 工具的组合）"},
    )

    agent_key: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="智能体调用键：业务按它取装配好的图"
    )
    agent_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", comment="展示名称（页面与日志用）"
    )
    model_config_key: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="引用的对话模型标识（sbp_ai_system_model_config.model_config_key）"
    )
    prompt_template_name: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="引用的提示词模板名（同 name 下版本单调递增）"
    )
    prompt_template_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=FOLLOW_PUBLISHED_VERSION,
        server_default=text("0"),
        comment="钉选的模板版本；0 = 跟随发布版（active 中版本最大者）",
    )
    tools_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
        comment="工具清单（按名字解析）；当前注册表为空，属于预留接入点",
    )
    middleware_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
        comment="附加中间件清单（按名字解析）；动态业务约束中间件由装配层固定加载，不写在这里",
    )
    description: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", comment="适用场景说明（改配置时给人看的）"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
        comment="是否启用：停用后不参与装配（记录保留）",
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
        comment="是否默认智能体：默认行装配失败时退到第一条可用的",
    )
    sort: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"), comment="排序号：列表升序，小的在前"
    )

    def tools(self) -> tuple[str, ...]:
        """工具名清单（``None`` 与缺列都归一为空）。"""
        return tuple(str(name) for name in (self.tools_json or []))

    def middleware(self) -> tuple[str, ...]:
        """附加中间件名清单（``None`` 与缺列都归一为空）。"""
        return tuple(str(name) for name in (self.middleware_json or []))


__all__ = ["FOLLOW_PUBLISHED_VERSION", "SystemAgentConfigModel"]
