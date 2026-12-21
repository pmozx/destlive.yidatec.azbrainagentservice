"""模型档案、构造与运行时装配（规范 14.1.2 / L27 的代码落地点）。

对外三件事：用途标识 / 模型档案（:func:`load_profile`）、模型实例构造
（:class:`ChatModelBuilder`）、进程级装配与取用（:func:`get_model_runtime`）。

**三段分居**（参照 py03，改任一层的状态都不需要读另一层的表）：

1. ``registry``：读配置表 → 带 TTL 的全量快照 → 按用途解析 :class:`ModelProfile`；
2. ``model_builder``：档案 → 厂商客户端（provider 归一、参数装配、实例与连接池缓存），
   构造工厂可注入，单测不必触网；
3. ``model_runtime``：把当前对话行摊成装配报告（可用 / 失败 / 缺默认行），按档案给实例，
   并在关停时收池。单行配置写错只跳过该行，不影响同批其它模型；
4. ``assembly``：配置行 + 已装配模型 + 发布版模板 → ``create_agent`` 编出的图（含工具接入点、
   动态业务约束中间件、指纹复用与单条失败隔离）；
5. ``scenes``：场景登记（场景键 → 用途 → 是否成图）与取用值对象；解析 / 二判这类非图场景
   经 ``AgentRuntime.scene`` 取「模板 + 档案」，不各自读库。

``ModelProfile`` 承载「用途 → 模型 + 连接方式 + 默认参数 + 超时」，让灰度、成本归集与故障
切换能按用途单独执行。本包**只回答「用哪个模型、怎么连、参数与预算是多少」**，不决定调用方式：

- 问答生成（唯一路径）：启动期按配置行装配智能体（``get_agent_runtime``），生成阶段取图执行；
  没有直出回退实现（唯一定义在 ``app.modules.kb.chat.generation``）；
- 业务侧**不得**直接 ``from langchain.agents import create_agent``（装配集中在 ``assembly``），
  也**不得**使用已被取代的入口——``langgraph.prebuilt.create_react_agent``、``AgentExecutor``、
  ``LLMChain``（及旧 chain），更不得自己维护 ``messages.append(...)`` 的 ReAct 循环。

模型侧配置以配置表 ``sbp_ai_system_model_config`` 为**唯一真理源**（ADR-0009）：没有 env 回落，
也没有「默认行兜底」——档案只由场景行给出的模型键解析（:func:`load_profile`），键对应的启用
对话行不存在即 ``LookupError``，调用方归为「依赖不可用」（503）。因此业务侧只调 ``load_profile``，
不要再自己读任何 ``LLM_*`` / ``EMBEDDING_*`` / ``RERANK_*`` 环境变量（它们已不存在）。
"""

from .assembly import (
    AgentAssemblyReport,
    AgentConfigRow,
    AgentGraph,
    AgentRuntime,
    AnswerAgentState,
    get_agent_runtime,
    reset_agent_runtime,
)
from .model_builder import ChatModelBuilder, chat_provider
from .model_runtime import (
    ModelAssemblyReport,
    ModelRuntime,
    get_model_runtime,
    reset_model_runtime,
    service_verdict,
)
from .profiles import (
    ALLOWED_CONFIG_KEYS,
    PURPOSES,
    PURPOSE_DEC_ANSWER,
    PURPOSE_GRADE_JUDGE,
    PURPOSE_KB_ANSWER,
    PURPOSE_PARSE_FAQ,
    PURPOSE_PARSE_SUGGESTED,
    PURPOSE_QC_REPORT_SUMMARY,
    PURPOSE_QC_RULE_JUDGE,
    ModelProfile,
    build_profile,
)
from .registry import (
    ModelConfigRegistry,
    ModelConfigRow,
    get_model_config_registry,
    invalidate_model_config_cache,
    load_profile,
    reset_model_config_registry,
)
from .scenes import (
    DEFAULT_MODEL_KEY,
    SCENES,
    SCENE_DEC_ANSWER,
    SCENE_GRADE_JUDGE,
    SCENE_KB_ANSWER,
    SCENE_PARSE_FAQ,
    SCENE_PARSE_SUGGEST,
    SCENE_QC_REPORT_SUMMARY,
    SCENE_QC_RULE_JUDGE,
    SceneAssets,
    SceneSpec,
    SceneUnavailableError,
    ignore_model_key,
    scene_spec,
)

__all__ = [
    "ALLOWED_CONFIG_KEYS",
    "DEFAULT_MODEL_KEY",
    "PURPOSES",
    "PURPOSE_DEC_ANSWER",
    "PURPOSE_GRADE_JUDGE",
    "PURPOSE_KB_ANSWER",
    "PURPOSE_PARSE_FAQ",
    "PURPOSE_PARSE_SUGGESTED",
    "PURPOSE_QC_REPORT_SUMMARY",
    "PURPOSE_QC_RULE_JUDGE",
    "SCENES",
    "SCENE_DEC_ANSWER",
    "SCENE_GRADE_JUDGE",
    "SCENE_KB_ANSWER",
    "SCENE_PARSE_FAQ",
    "SCENE_PARSE_SUGGEST",
    "SCENE_QC_REPORT_SUMMARY",
    "SCENE_QC_RULE_JUDGE",
    "AgentAssemblyReport",
    "AgentConfigRow",
    "AgentGraph",
    "AgentRuntime",
    "AnswerAgentState",
    "ChatModelBuilder",
    "ModelAssemblyReport",
    "ModelConfigRegistry",
    "ModelConfigRow",
    "ModelProfile",
    "ModelRuntime",
    "SceneAssets",
    "SceneSpec",
    "SceneUnavailableError",
    "build_profile",
    "chat_provider",
    "get_agent_runtime",
    "get_model_config_registry",
    "get_model_runtime",
    "ignore_model_key",
    "invalidate_model_config_cache",
    "load_profile",
    "reset_agent_runtime",
    "reset_model_config_registry",
    "reset_model_runtime",
    "scene_spec",
    "service_verdict",
]
