"""装配快照的出参模型。

页面关心三件事：**运行时里现在有哪些键**（``agent_keys``）、**库里配了哪些行**（``rows``）、
**两边对不对得上**（``consistent`` / ``pending_reload``）。放在同一个响应里，管理端不必
自己拼两个接口的结果去猜「刚才那次保存到底生效没有」。

``fingerprints`` 只回显、不做解释：它是「模型 + 模板 + 工具」的摘要，两个环境对不上时，
这一串就是最快的比对凭据。
"""

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class AgentRuntimeRowOutSchema(BaseModel):
    """库里的一行配置，附带它在当前装配里的结果。"""

    agent_key: str = Field(..., description="智能体调用键")
    agent_name: str = Field(default="", description="展示名称")
    model_config_key: str = Field(..., description="引用的对话模型标识")
    prompt_template_name: str = Field(..., description="引用的提示词模板名")
    prompt_template_version: int = Field(default=0, description="钉选的模板版本；0 = 跟随发布版")
    enabled: bool = Field(default=True, description="是否启用（停用行不参与装配）")
    is_default: bool = Field(default=False, description="库里的默认标记")
    sort: int = Field(default=0, description="排序号")
    built: bool = Field(default=False, description="是否在当前运行时里装配成功")
    failure: str = Field(default="", description="装配失败原因；成功或未参与装配时为空")


class AgentRuntimeOutSchema(BaseModel):
    """一次装配快照：``GET`` 读内存，``POST /reload`` 重建后再读。"""

    agent_keys: list[str] = Field(default_factory=list, description="可用智能体键")
    failures: dict[str, str] = Field(default_factory=dict, description="装配失败的键 → 原因")
    default_key: str | None = Field(default=None, description="本次解析出的默认智能体")
    loaded_at: DateTimeStr | None = Field(default=None, description="本次装配时间；从未装配为空")
    fingerprints: dict[str, str] = Field(default_factory=dict, description="每个键的装配指纹")
    rows: list[AgentRuntimeRowOutSchema] = Field(default_factory=list, description="库里的全部配置行（含停用）")
    consistent: bool = Field(
        default=False, description="运行时可用键集合与库里启用行一致，且没有装配失败"
    )
    pending_reload: bool = Field(
        default=False, description="装配后被标记过期（保存过配置或发布过模板），等一次 reload"
    )


__all__ = ["AgentRuntimeOutSchema", "AgentRuntimeRowOutSchema"]
