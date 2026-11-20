"""提示词模板的发布版解析与渲染（表 ``sbp_ai_system_prompt_template`` 的消费侧）。

这张表原先建好却零消费：管理端能写版本，装配侧却各自硬编码提示词、读不到。本模块补上
「取发布版 → 渲染」这条唯一的读路径，让改模板真的能改行为。

三条口径：

1. **发布版是靠 status 说话，不是靠最新一行**：同一 ``name`` 下取 ``version`` 最大的
   ``active`` 行；``draft``（待审稿）与 ``retired``（已下线）不参与装配。取「最新一行」
   会把没审完的草稿直接放上线。
2. **变量取值只来自模板自己的默认值**：渲染器不读调用方入参、不读 env——模板声明的
   ``variables`` 就是唯一取值来源。声明为必填（值为 ``null``）却没人给默认值时**明确失败**，
   而不是静默替换成空串：一句「回答使用」后面什么都没有的提示词，模型会自己发挥。
3. **多余变量不静默吞掉**：模板里声明了却没用到的变量记一条 warning（要么渲染成功且有据
   可查，要么明确失败）。这通常是删占位符时忘了同步 ``variables``，或变量名拼错。
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.database import async_session_factory
from app.core.logger import logger

from .crud import SystemPromptTemplateCRUD
from .model import STATUS_ACTIVE, SystemPromptTemplateModel

#: 模板占位符：``{{var}}``（与 LangChain 的 ``{var}`` 区分开，模板正文里可以安全写花括号）
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class PromptTemplateError(Exception):
    """模板不可装配：未发布、或必填变量没有默认值。

    消息面向运维（指明模板名、版本、变量名），由装配侧决定转成哪种 HTTP 语义。
    """


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    """一份可直接塞进系统消息的发布版提示词。

    ``text`` 是按**模板默认值**渲染的结果（装配期算指纹、没有覆盖时直接用）；``template`` 与
    ``variables`` 留着原文与默认值，供每轮带变量的重渲染——当前只有语言：契约 #14 的
    ``options.language`` 就靠它进提示词，否则装配期一渲染，请求里的语言永远进不去。
    """

    name: str
    version: int
    text: str
    template: str = ""
    variables: dict[str, Any] = field(default_factory=dict)

    def render(self, overrides: Mapping[str, Any] | None = None) -> str:
        """按「模板默认值 + 本轮覆盖」渲染正文。

        只采纳模板声明过的变量：多传的键不会触发「未使用变量」告警，也不会凭空造出新变量。
        没有原文（手工构造的提示词）或没有覆盖时，返回装配期渲染好的 ``text``。

        Args:
            overrides: 本轮的变量取值（例如请求带来的语言）。

        Returns:
            str: 渲染后的正文。
        """
        accepted = {key: value for key, value in (overrides or {}).items() if key in self.variables}
        if not accepted or not self.template:
            return self.text
        return render_template(self.template, {**self.variables, **accepted}, source=f"{self.name}@v{self.version}")


def select_published(rows: Sequence[SystemPromptTemplateModel]) -> SystemPromptTemplateModel | None:
    """同一 ``name`` 的多版本里挑发布版：``active`` 中 ``version`` 最大的一行。

    Args:
        rows: 该名字下的全部版本（可含 draft / retired）。

    Returns:
        SystemPromptTemplateModel | None: 发布版；没有 active 版本时是 ``None``。
    """
    active = [row for row in rows if row.status == STATUS_ACTIVE]
    if not active:
        return None
    return max(active, key=lambda row: row.version or 0)


def render_template(
    template: str,
    variables: Mapping[str, Any] | None = None,
    *,
    source: str = "",
) -> str:
    """按变量默认值渲染模板；必填缺默认值即失败，多余变量记 warning。

    Args:
        template: 模板正文，占位符写作 ``{{var}}``。
        variables: 变量默认值（``None`` 表示必填）；渲染**只**从这里取值。
        source: 日志与报错里的来源标注，通常是 ``名称@v版本``。

    Returns:
        str: 渲染后的正文；模板里没有占位符时原样返回。

    Raises:
        PromptTemplateError: 有占位符没拿到值（未声明或声明为必填）。
    """
    values = dict(variables or {})
    used: set[str] = set()
    missing: list[str] = []

    def _substitute(match: re.Match[str]) -> str:
        name = match.group(1)
        used.add(name)
        value = values.get(name)
        if value is None:
            missing.append(name)
            return match.group(0)
        return str(value)

    text = _PLACEHOLDER.sub(_substitute, template or "")
    if missing:
        names = ", ".join(sorted(set(missing)))
        raise PromptTemplateError(
            f"提示词模板 {source or '（未标注）'} 的变量没有默认值：{names}；"
            "在模板 variables 里给默认值（或在装配时提供取值）后才能渲染"
        )
    unused = sorted(set(values) - used)
    if unused:
        logger.warning(
            "提示词模板 {} 声明了未使用的变量，已忽略：{}",
            source or "-",
            unused,
        )
    return text


async def load_version(name: str, *, version: int = 0) -> RenderedPrompt:
    """按版本取模板并渲染；``version=0`` 表示跟随发布版。

    钉选版本（大于 0）必须存在且仍为 ``active``：拿一条已下线的版本回来装配，等于把
    已经被退役的话术重新放上线，报错比“能用”更接近运维的本意（把版本改回 0 或先重新发布）。

    Args:
        name: 模板名（同 name 下版本单调递增）。
        version: 钉选的版本号；0 表示发布版（``active`` 中最大版本）。

    Returns:
        RenderedPrompt: 名称、版本与渲染后的正文。

    Raises:
        PromptTemplateError: 没有这个版本、版本不是 active、没有发布版，或必填变量缺默认值。
    """
    async with async_session_factory() as session:
        rows = await SystemPromptTemplateCRUD(session).get_list(name=name)
    if version and version > 0:
        row = next((item for item in rows if (item.version or 0) == version), None)
        if row is None:
            raise PromptTemplateError(f"提示词模板 {name} 的 v{version} 不存在（配置里钉选的版本号写错了？）")
        if row.status != STATUS_ACTIVE:
            raise PromptTemplateError(
                f"提示词模板 {name} 的 v{version} 当前是 {row.status}，不能用于装配："
                "先把该版本发布为 active，或把智能体配置的模板版本改回 0（跟随发布版）"
            )
    else:
        row = select_published(rows)
        if row is None:
            raise PromptTemplateError(
                f"提示词模板 {name} 未发布：需要一条 status={STATUS_ACTIVE} 的版本，"
                "draft / retired 不参与装配"
            )
    return RenderedPrompt(
        name=row.name,
        version=row.version,
        text=render_template(row.template, row.variables, source=f"{row.name}@v{row.version}"),
        template=row.template or "",
        variables=dict(row.variables or {}),
    )


async def load_published(name: str) -> RenderedPrompt:
    """取出 ``name`` 的发布版并渲染成最终提示词正文。

    Args:
        name: 模板名（同 name 下版本单调递增）。

    Returns:
        RenderedPrompt: 名称、版本与渲染后的正文。

    Raises:
        PromptTemplateError: 没有 active 版本（未发布），或必填变量缺默认值。
    """
    return await load_version(name)


__all__ = [
    "PromptTemplateError",
    "RenderedPrompt",
    "load_published",
    "load_version",
    "render_template",
    "select_published",
]
