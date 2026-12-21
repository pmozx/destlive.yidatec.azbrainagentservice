"""场景登记：``场景键 → 模型用途 → 是否装配成图`` 的只读对照表，以及取用场景时的值对象。

为什么需要这一层：``PURPOSE_*`` 回答「预算与内置参数取哪套」，``sbp_ai_system_agent_config``
回答「用哪个模型 + 哪套模板」，两者之间缺一张对表。解析 FAQ 提取、建议元数据、证据二判这些
**不装配成图**的场景也要吃「模板发布版 + 模型档案」，而且必须与问答走同一条读取路径，否则
「改模板就能改行为」只对问答成立。

三条口径：

1. **场景是代码接缝，不是运维可配项**：表只写在代码里，``agent_config`` 不加列；运维改的是
   那张表的「模型键 / 模板名 / 版本」，改不了「哪个键属于哪个用途」。
2. **登记行缺失即明确失败**：存量库没补种子时抛 :class:`SceneUnavailableError`（503，文案
   指明缺哪一行），而不是悄悄回落到代码里的旧骨架——否则「模板改了没生效」无从发现。
3. **模板未发布原样上抛**：``PromptTemplateError`` 归调用方决定致命性（FAQ 任务失败，建议
   元数据降级，二判 fail-open），取用口本身不分叉。
4. **契约 ``model_key`` 已废弃**：字段与校验照旧（契约没改），取值不参与选型——模型只由
   该场景行的 ``model_config_key`` 决定（ADR-0009），:func:`ignore_model_key` 负责留痕。

``SceneAssets`` 是唯一被调用方看到的值对象：渲染好的骨架、同一行给出的模型档案，以及写进
日志与解析步骤台账的 ``模板名@版本``。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from fastapi import status

from app.core.exceptions import CustomException
from app.core.logger import logger

from .profiles import (
    ModelProfile,
    PURPOSE_DEC_ANSWER,
    PURPOSE_GRADE_JUDGE,
    PURPOSE_KB_ANSWER,
    PURPOSE_PARSE_FAQ,
    PURPOSE_PARSE_SUGGESTED,
    PURPOSE_QC_REPORT_SUMMARY,
    PURPOSE_QC_RULE_JUDGE,
)

if TYPE_CHECKING:  # 只在类型标注里出现：运行期不把 modules 的包级导入带进 core
    from app.modules.system.prompt_template.service import RenderedPrompt

#: 场景键（同时是 ``sbp_ai_system_agent_config.agent_key``）
SCENE_KB_ANSWER = "kb-answer"
SCENE_PARSE_FAQ = "parse-faq"
SCENE_PARSE_SUGGEST = "parse-suggest"
SCENE_GRADE_JUDGE = "kb-grade-judge"
SCENE_QC_RULE_JUDGE = "qc-rule-judge"
SCENE_QC_REPORT_SUMMARY = "qc-report-summary"
SCENE_DEC_ANSWER = "dec-answer"

#: 契约 ``model_key`` 的「未指定」写法：该字段已废弃，只有这个取值不带任何语义
DEFAULT_MODEL_KEY = "default"


@dataclass(frozen=True, slots=True)
class SceneSpec:
    """一个场景的静态身份：调用键、模型用途、是否装配成图。"""

    key: str
    purpose: str
    graph: bool
    label: str


#: 场景登记表：键是调用键，值是「用途 + 是否成图 + 展示名」
SCENES: Mapping[str, SceneSpec] = MappingProxyType(
    {
        SCENE_KB_ANSWER: SceneSpec(key=SCENE_KB_ANSWER, purpose=PURPOSE_KB_ANSWER, graph=True, label="知识问答"),
        SCENE_PARSE_FAQ: SceneSpec(key=SCENE_PARSE_FAQ, purpose=PURPOSE_PARSE_FAQ, graph=False, label="FAQ 提取"),
        SCENE_PARSE_SUGGEST: SceneSpec(
            key=SCENE_PARSE_SUGGEST, purpose=PURPOSE_PARSE_SUGGESTED, graph=False, label="建议元数据"
        ),
        SCENE_GRADE_JUDGE: SceneSpec(
            key=SCENE_GRADE_JUDGE, purpose=PURPOSE_GRADE_JUDGE, graph=False, label="证据二判"
        ),
        SCENE_QC_RULE_JUDGE: SceneSpec(
            key=SCENE_QC_RULE_JUDGE, purpose=PURPOSE_QC_RULE_JUDGE, graph=False, label="规则判定"
        ),
        SCENE_QC_REPORT_SUMMARY: SceneSpec(
            key=SCENE_QC_REPORT_SUMMARY,
            purpose=PURPOSE_QC_REPORT_SUMMARY,
            graph=False,
            label="报告摘要",
        ),
        SCENE_DEC_ANSWER: SceneSpec(
            key=SCENE_DEC_ANSWER,
            purpose=PURPOSE_DEC_ANSWER,
            graph=False,
            label="旅程话术",
        ),
    }
)


@dataclass(frozen=True, slots=True)
class SceneAssets:
    """一次取用的结果：骨架（已按默认值渲染）+ 模型档案 + 可读编号。

    ``template`` 保留模板原文与变量默认值，调用方要按本轮语言重渲染时调
    ``template.render({"language": ...})``，不要自己拼接字符串。
    """

    key: str
    purpose: str
    graph: bool
    template: "RenderedPrompt"
    profile: ModelProfile
    model_key: str

    @property
    def label(self) -> str:
        """日志与步骤台账里的模板编号：``模板名@v版本``。"""
        return f"{self.template.name}@v{self.template.version}"


class SceneUnavailableError(CustomException):
    """场景不可用：配置表缺这一行，或该行装配失败（模型键 / 模板未发布）。

    复用 503 而不是新增契约错误码：业务侧把它归到「依赖不可用」，与「没有可用智能体」同口径。
    文案要能直接说清缺什么——这张表平时没人看，报错是唯一的发现路径。
    """


def scene_spec(key: str) -> SceneSpec | None:
    """按调用键取场景登记（未登记返回 ``None``，由调用方决定是否按旧行为处理）。

    Args:
        key: 场景键（``sbp_ai_system_agent_config.agent_key``）。

    Returns:
        该场景的静态身份；键未登记时是 ``None``。
    """
    return SCENES.get(key)


def unavailable_error(scene_key: str, reason: str = "") -> SceneUnavailableError:
    """构造「场景不可用」异常：区分「缺行」与「行装配失败」两种原因。

    Args:
        scene_key: 取用失败的场景键。
        reason: 装配期的失败原因；空串表示配置表里根本没有这一行。

    Returns:
        可直接上抛的 503 异常，文案分别指向补种子 / 修配置 + 重载。
    """
    if reason:
        msg = (
            f"场景 {scene_key} 不可用：{reason}。"
            "请修正 sbp_ai_system_agent_config 中该行引用的模型或模板，然后调用 "
            "POST /api/v1/system/agent-runtime/reload 重载装配"
        )
    else:
        msg = (
            f"场景 {scene_key} 未登记：sbp_ai_system_agent_config 缺少 agent_key={scene_key} 这一行。"
            "新库由启动种子补齐；存量库执行运维 SQL（提示词模板多场景 spec 第 8 节）后调用 "
            "POST /api/v1/system/agent-runtime/reload"
        )
    return SceneUnavailableError(msg=msg, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


def ignore_model_key(value: str | None, *, surface: str) -> None:
    """废弃契约字段 ``model_key``：保留字段与校验，取值不参与选型。

    模型只由 ``sbp_ai_system_agent_config`` 的场景行决定（ADR-0009），调用方传什么都不能
    换模型；非 ``default`` 的取值说明对面还在按旧约定配置，留一条 info 日志便于排查。

    Args:
        value: 调用方传来的 ``model_key``；``None`` / 空串按「未传」处理。
        surface: 接口或步骤标识（如 ``#01 解析受理``），进日志定位来源。
    """
    text = (value or "").strip()
    if text and text != DEFAULT_MODEL_KEY:
        logger.info(
            "{} 收到非 default 的 model_key={}：该字段已废弃，模型以配置表场景行为准", surface, text
        )


__all__ = [
    "DEFAULT_MODEL_KEY",
    "SCENES",
    "SCENE_DEC_ANSWER",
    "SCENE_GRADE_JUDGE",
    "SCENE_KB_ANSWER",
    "SCENE_PARSE_FAQ",
    "SCENE_PARSE_SUGGEST",
    "SCENE_QC_REPORT_SUMMARY",
    "SCENE_QC_RULE_JUDGE",
    "SceneAssets",
    "SceneSpec",
    "SceneUnavailableError",
    "ignore_model_key",
    "scene_spec",
    "unavailable_error",
]
