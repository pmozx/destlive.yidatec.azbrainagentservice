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

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.database import async_session_factory
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.query import PageRequest, Query
from app.modules.system.agent_config.model import FOLLOW_PUBLISHED_VERSION, SystemAgentConfigModel

from .crud import SystemPromptTemplateCRUD
from .model import (
    STATUS_ACTIVE,
    STATUS_DRAFT,
    STATUS_RETIRED,
    SystemPromptTemplateModel,
)
from .schema import (
    SystemPromptTemplateCreateSchema,
    SystemPromptTemplateOutSchema,
    SystemPromptTemplateQueryParam,
    SystemPromptTemplateReferenceOutSchema,
)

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


# ══════════════════════════════════════════════════════════════════════
#  管理端：版本追加、发布 / 下线、预览与引用查询
# ══════════════════════════════════════════════════════════════════════


def template_variables(template: str) -> set[str]:
    """正文里用到的占位符名（去重）。

    Args:
        template: 模板正文。

    Returns:
        set[str]: 占位符名集合；没有占位符时为空集。
    """
    return {match.group(1) for match in _PLACEHOLDER.finditer(template or "")}


def undeclared_variables(template: str, variables: Mapping[str, Any] | None) -> list[str]:
    """正文用了却没在 ``variables`` 里声明的占位符。

    这类模板能存进去、但装配期一定渲染失败（:func:`render_template` 拒绝静默替换空串），
    所以在保存前就要拦下。

    Args:
        template: 模板正文。
        variables: 声明的变量默认值。

    Returns:
        list[str]: 未声明的占位符名，升序。
    """
    return sorted(template_variables(template) - set(variables or {}))


def preview_template(
    template: str,
    variables: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """预览一份还没存库的模板：渲染正文，并把三类问题分开列出。

    不抛异常：页面拿到的应该是「哪里不对」，不是一句 500。有硬错误
    （未声明占位符、必填缺默认值）时 ``rendered`` 为空串——不给出半个渲染结果误导人。

    Args:
        template: 模板正文。
        variables: 变量默认值（``None`` 值表示必填）。

    Returns:
        dict[str, Any]: ``rendered`` / ``undeclared`` / ``missing_values`` / ``unused``。
    """
    declared = dict(variables or {})
    used = template_variables(template)
    undeclared = sorted(used - set(declared))
    missing_values = sorted(name for name in used if declared.get(name) is None)
    unused = sorted(set(declared) - used)
    if undeclared or missing_values:
        return {"rendered": "", "undeclared": undeclared, "missing_values": missing_values, "unused": unused}
    # 只把用到的变量交给渲染器：未使用的由上面单独报告，不必再触发一次 warning
    rendered = render_template(template, {name: declared[name] for name in used}, source="preview")
    return {"rendered": rendered, "undeclared": [], "missing_values": [], "unused": unused}


class SystemPromptTemplateService:
    """提示词模板的页面侧服务（版本追加 + 发布 / 下线 + 预览 + 引用查询）。

    四条只有本层做：

    1. **版本号在这里分配**（``max(version) + 1``）：让页面填版本号，两次并发新建就会
       撞上 ``uq(name, version)``，报出来的是数据库错而不是「再点一次」；
    2. **状态只走动作**：发布 = 本行 active + 同 name 其余 active 降 retired；下线 = 两条硬
       拦截（被钉住 / 最后一个 active 且有跟随者），而不是等人到装配失败里去找原因；
    3. **保存前校验占位符**：未声明的占位符一定会让装配失败，没必要先存再炸；
    4. **写完成功就让装配快照过期**：模板一改，用它装配的智能体必须重建；真正重建由
       页面紧接着调的 ``POST /system/agent-runtime/reload`` 完成——本层此刻还在未提交
       事务里，直接 ``ensure_loaded()`` 只会读到旧行。
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = SystemPromptTemplateCRUD(db)

    # ── 查询 ──────────────────────────────────────────────────────────

    async def page(
        self,
        page: PageRequest,
        search: SystemPromptTemplateQueryParam | None = None,
    ) -> PageResultSchema[SystemPromptTemplateOutSchema]:
        """分页查询：同 name 下版本大的在前（页面直接当版本时间线用）。

        Args:
            page: 分页与排序请求；没传排序时用版本时间线顺序。
            search: 名称 / 模块 / 状态筛选，三者可叠加。
        """
        return await self.crud.page(
            page.with_default_order([("name", "asc"), ("version", "desc")]),
            query=Query.of(search),
            out_schema=SystemPromptTemplateOutSchema,
        )

    async def detail(self, id: int) -> SystemPromptTemplateOutSchema:
        """单条详情（一个版本）。

        Args:
            id: 模板版本的主键。
        """
        return await self.crud.get_or_404(
            id=id,
            msg="模板版本不存在",
            out_schema=SystemPromptTemplateOutSchema,
        )

    async def references(self, name: str) -> list[SystemPromptTemplateReferenceOutSchema]:
        """哪些智能体引用了这个模板名（含停用行：页面要能解释「下线会影响谁」）。

        Args:
            name: 模板名；同名的所有版本共一组引用。
        """
        return [
            SystemPromptTemplateReferenceOutSchema(
                agent_key=row.agent_key,
                agent_name=row.agent_name or "",
                prompt_template_version=row.prompt_template_version or 0,
                enabled=row.enabled,
            )
            for row in await self._agent_rows()
            if row.prompt_template_name == name
        ]

    # ── 版本动作 ──────────────────────────────────────────────────────

    async def create_version(self, data: SystemPromptTemplateCreateSchema) -> SystemPromptTemplateOutSchema:
        """新增一版（落库即 draft，版本号 ``max + 1``）。

        Args:
            data: 模板名、正文与变量默认值；模块决定页面分组。

        Raises:
            CustomException: 正文里的占位符没在 ``variables`` 里声明，400。
        """
        undeclared = undeclared_variables(data.template, data.variables)
        if undeclared:
            raise CustomException(
                msg=f"模板正文里的占位符没有在 variables 中声明：{'、'.join(undeclared)}；"
                "声明后才能渲染（值为 null 表示必填，渲染时由调用方覆盖）",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        versions = await self._versions(data.name)
        # default=0：全新的模板名没有历史版本，这里是第一个版本而不是报错
        version = max(((row.version or 0) for row in versions), default=0) + 1
        obj = await self.crud.create(
            {
                "name": data.name,
                "module": data.module,
                "version": version,
                "template": data.template,
                "variables": data.variables,
                "remark": data.remark,
                "status": STATUS_DRAFT,
            }
        )
        logger.info("新增提示词模板版本：{}@v{} module={}", obj.name, obj.version, obj.module)
        return SystemPromptTemplateOutSchema.model_validate(obj)

    async def publish(self, id: int) -> SystemPromptTemplateOutSchema:
        """发布一个版本：本行 active，同 name 其余 active 降 retired。

        Args:
            id: 要发布的模板版本主键。

        Raises:
            CustomException: 已下线的版本不能重新发布（要改就新建一版），400。
        """
        row = await self.crud.get_or_404(id=id, msg="模板版本不存在")
        if row.status == STATUS_RETIRED:
            raise CustomException(
                msg=f"{row.name}@v{row.version} 已下线，不能再发布；要恢复话术请基于它新建一个版本",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if row.status != STATUS_ACTIVE:
            siblings = [item for item in await self._versions(row.name) if item.id != row.id and item.status == STATUS_ACTIVE]
            if siblings:
                await self.crud.set([item.id for item in siblings], status=STATUS_RETIRED)
            row = await self.crud.update(row.id, {"status": STATUS_ACTIVE})
        self._invalidate_assembly()
        logger.info("发布提示词模板：{}@v{}（同名的其它 active 版本已降为 retired）", row.name, row.version)
        return SystemPromptTemplateOutSchema.model_validate(row)

    async def retire(self, id: int) -> SystemPromptTemplateOutSchema:
        """下线一个 active 版本：被钉住或断了跟随者退路都拒绝。

        Args:
            id: 要下线的模板版本主键。

        Raises:
            CustomException: 非 active 行、被智能体钉住、或是最后一个发布版且有跟随者，400。
        """
        row = await self.crud.get_or_404(id=id, msg="模板版本不存在")
        if row.status != STATUS_ACTIVE:
            raise CustomException(
                msg=f"{row.name}@v{row.version} 当前是 {row.status}，只有已发布的版本可以下线",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        usages = [item for item in await self._agent_rows() if item.prompt_template_name == row.name and item.enabled]
        pinned = [item for item in usages if (item.prompt_template_version or 0) == row.version]
        if pinned:
            keys = "、".join(item.agent_key for item in pinned)
            raise CustomException(
                msg=f"{row.name}@v{row.version} 被智能体 {keys} 钉住，不能下线；"
                "先把它们的模板版本改回 0（跟随发布版）或改钉别的版本",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        followers = [item.agent_key for item in usages if (item.prompt_template_version or 0) == FOLLOW_PUBLISHED_VERSION]
        remaining = [item for item in await self._versions(row.name) if item.id != row.id and item.status == STATUS_ACTIVE]
        if followers and not remaining:
            raise CustomException(
                msg=f"{row.name}@v{row.version} 是唯一的发布版，智能体 {'、'.join(followers)} 跟随发布版，"
                "下线会让它们没有模板可用；先发布另一个版本再下线",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        obj = await self.crud.update(row.id, {"status": STATUS_RETIRED})
        self._invalidate_assembly()
        logger.info("下线提示词模板：{}@v{}", obj.name, obj.version)
        return SystemPromptTemplateOutSchema.model_validate(obj)

    # ── 内部辅助 ──────────────────────────────────────────────────────

    async def _versions(self, name: str) -> Sequence[SystemPromptTemplateModel]:
        """该名字下的全部版本（含 draft / retired）。"""
        return await self.crud.get_list(name=name)

    async def _agent_rows(self) -> Sequence[SystemAgentConfigModel]:
        """全部智能体配置行（含停用）：引用关系要完整，否则下线时看不见停用行。"""
        from app.modules.system.agent_config.crud import SystemAgentConfigCRUD  # 跨纵切引用，按需导入

        return await SystemAgentConfigCRUD(self.db).get_list()

    @staticmethod
    def _invalidate_assembly() -> None:
        """让装配快照过期（延迟导入：``app.core.agents.assembly`` 反向依赖本模块）。"""
        from app.core.agents.assembly import invalidate_agent_assembly

        invalidate_agent_assembly()


__all__ = [
    "PromptTemplateError",
    "RenderedPrompt",
    "SystemPromptTemplateService",
    "load_published",
    "load_version",
    "preview_template",
    "render_template",
    "select_published",
    "template_variables",
    "undeclared_variables",
]
