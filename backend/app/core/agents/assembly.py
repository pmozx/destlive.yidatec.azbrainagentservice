"""智能体装配：一行配置 → 可调用的图 + 装配事实（可用 / 失败 / 默认 / 指纹）。

三件事，与 ``model_runtime`` 的分工是「那边回答用哪个模型，这边回答哪套模型 + 提示词 + 工具
组成一个可调用的智能体」：

1. **装配**：配置行 + 已装配模型 + 已发布（或钉选版本）的模板 → ``create_agent`` 编出的图。
   工具与附加中间件按名字解析；当前注册表为空（工具接入点预留），配置里写了未注册的名字
   会得到一条可读失败，而不是静默忽略一个本该生效的工具。
2. **失败隔离**：单条失败（模型键缺失 / 模板未发布 / 工厂抛错）只进失败清单并记 error，
   同批其它条目照常可用；整批无可用条目时业务侧取不到智能体，按「当前没有可用智能体」
   失败（503，复用既有错误码，不新增契约错误）。
3. **指纹复用**：模型键、模板版本与正文、工具与中间件清单的摘要都没变时复用上一版实例，
   只重建受影响的条目——重载配置不该把所有图都重建一遍。
4. **场景取用**：解析 FAQ、建议元数据、证据二判不装配成图，但也要吃「模板发布版 + 模型档案」，
   走 :meth:`AgentRuntime.scene` 这一个只读口（登记表见 ``.scenes``）。它们与图场景同一批
   装配、同一份快照、同一套失败口径，区别只是不建图。

**业务约束的层级**：GSI 每轮的 ``prompt_text`` 由动态提示词中间件在模型调用前拼进 system，
且排在骨架之前（与直出路径的顺序一致）。骨架（模板发布版）回答「你是谁、引用怎么标」，
业务约束回答「这一轮怎么答」，两件事分开存放、在 system 里汇合，都不进 user 消息——
证据与本轮问题才在 user 里，且位于历史之后。
"""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NotRequired, Protocol

from fastapi import status
from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware, ModelRequest, dynamic_prompt, wrap_model_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.core.exceptions import CustomException
from app.core.logger import logger

from .model_runtime import get_model_runtime
from .profiles import ModelProfile, PURPOSE_KB_ANSWER
from .registry import load_profile
from .scenes import SceneAssets, scene_spec, unavailable_error

if TYPE_CHECKING:  # 只有取模板时才需要，装配层其余部分不依赖 modules 的包级导入
    from app.modules.system.prompt_template.service import RenderedPrompt


class AnswerAgentState(AgentState):
    """问答智能体状态：框架自带 ``messages`` 之外，多三点「只在本轮生效」的输入。

    ``business_prompt`` 是本轮业务约束（进 system），``language`` 是本轮回答语言（由模板的
    ``{{language}}`` 变量渲染进 system），``max_tokens`` 是本轮输出上限（进模型调用参数）——
    三者都由编排层每轮写入，不靠改配置或重建图。
    """

    business_prompt: NotRequired[str]
    language: NotRequired[str]
    max_tokens: NotRequired[int]


class AgentStateView(Protocol):
    """读线程状态的最小面：问答只关心图状态里的 ``values``（消息就在那里）。"""

    values: dict[str, Any]


class AgentGraph(Protocol):
    """已编译图的最小调用面：一次性调用、流式增量、读状态（超预算判断用）。"""

    async def ainvoke(
        self, data: dict[str, Any], config: RunnableConfig | None = None
    ) -> dict[str, Any]:
        """跑一轮，返回最终状态。

        Args:
            data: 初始状态（``messages`` 与本轮 ``business_prompt``）。
            config: 运行配置（``thread_id`` 在这里）。
        """

    def astream(
        self,
        data: dict[str, Any],
        config: RunnableConfig | None = None,
        *,
        stream_mode: str = "messages",
    ) -> AsyncIterator[Any]:
        """按增量流式产出（``messages`` 模式给出 ``(chunk, metadata)`` 二元组）。

        Args:
            data: 初始状态（``messages`` 与本轮 ``business_prompt``）。
            config: 运行配置（``thread_id`` 在这里）。
            stream_mode: 流式模式，问答只取 ``messages``。
        """

    async def aget_state(self, config: RunnableConfig) -> AgentStateView:
        """读某个 thread 的当前状态（含已累积的消息）。

        Args:
            config: 运行配置（``thread_id`` 在这里）。

        Returns:
            AgentStateView: 状态视图，``values`` 为空字典即空线程。
        """


#: 配置行取数（测试注入替身用）：返回当前启用 + 排序后的行
RowsProvider = Callable[[], Awaitable[Sequence["AgentConfigRow"]]]
#: 模型键 → 已装配模型（默认走 ``load_profile`` + 模型运行时）
ModelLookup = Callable[[str], Awaitable[BaseChatModel]]
#: (模型键, 用途) → 档案（场景取用口用；默认走 ``load_profile`` 并校验该行存在）
ProfileLookup = Callable[[str, str], Awaitable[ModelProfile]]
#: (模板名, 钉选版本) → 渲染后的发布版/指定版本模板
TemplateLoader = Callable[[str, int], Awaitable["RenderedPrompt"]]
#: 装配工厂（默认是 ``langchain.agents.create_agent``，测试注入假工厂）
AgentFactory = Callable[..., AgentGraph]
#: checkpointer 取数（默认取启动期建好的那一个）
CheckpointerProvider = Callable[[], BaseCheckpointSaver]


@dataclass(frozen=True, slots=True)
class AgentConfigRow:
    """智能体配置行在装配期的快照（脱离 ORM 会话，避免关连接后再触发懒加载）。"""

    key: str
    name: str
    model_key: str
    template_name: str
    template_version: int = 0
    tools: tuple[str, ...] = ()
    middleware: tuple[str, ...] = ()
    is_default: bool = False


@dataclass(frozen=True, slots=True)
class AgentAssemblyReport:
    """一次装配的结果：启动日志、排障与管理侧回显共用。"""

    agent_keys: tuple[str, ...] = ()
    failures: dict[str, str] = field(default_factory=dict)
    default_key: str | None = None
    loaded_at: datetime | None = None
    fingerprints: dict[str, str] = field(default_factory=dict)


class AgentRuntime:
    """智能体装配与取用：一个进程一个实例（见模块末尾的 ``get_agent_runtime``）。

    构造参数全是依赖注入点：``rows_provider`` 决定配置从哪来，``model_lookup`` 决定
    模型怎么拿，``template_loader`` 决定模板怎么读，``agent_factory`` 决定图怎么建，
    ``checkpointer`` 决定会话后端。测试注入替身即可脱离数据库、网络与真实模型。
    """

    def __init__(
        self,
        *,
        rows_provider: RowsProvider | None = None,
        model_lookup: ModelLookup | None = None,
        profile_lookup: ProfileLookup | None = None,
        template_loader: TemplateLoader | None = None,
        agent_factory: AgentFactory | None = None,
        checkpointer: CheckpointerProvider | None = None,
    ) -> None:
        self._rows_provider = rows_provider or _load_rows
        self._model_lookup = model_lookup or _model_by_key
        self._profile_lookup = profile_lookup or _profile_by_key
        self._template_loader = template_loader or _load_template
        self._agent_factory = agent_factory or _create_agent
        self._checkpointer = checkpointer or _current_checkpointer
        self._agents: dict[str, AgentGraph] = {}
        self._assets: dict[str, SceneAssets] = {}
        self._fingerprints: dict[str, str] = {}
        self._report = AgentAssemblyReport()
        self._signature: tuple[Any, ...] | None = None
        self._lock = asyncio.Lock()

    @property
    def report(self) -> AgentAssemblyReport:
        """最近一次装配的结果（只读）。"""
        return self._report

    @property
    def stale(self) -> bool:
        """装配快照是否已被标记过期：配置写入或模板发布后为真，直到下一次重建。

        供管理端回显「运行时落后于库」：只看 :attr:`report` 分不出「刚保存完还没重载」
        和「已经重载过」——两种情况的 ``agent_keys`` 往往一模一样。
        """
        return self._signature is None

    def invalidate(self) -> None:
        """标记装配结果过期：下一次 :meth:`ensure_loaded` 重新读行并重建。

        只打标不查库（写配置的请求可能还在事务里），因此是同步方法。
        """
        self._signature = None

    async def ensure_loaded(self) -> AgentAssemblyReport:
        """按当前配置行装配全部智能体；行内容没变且未被置过期就复用上一版。

        Returns:
            AgentAssemblyReport: 可用键、失败清单、默认键、装配时间与每个键的指纹。
        """
        rows = await self._rows_provider()
        signature = tuple(_row_signature(row) for row in rows)
        if self._signature == signature:
            return self._report
        async with self._lock:
            if self._signature == signature:
                return self._report
            agents, assets, failures, fingerprints = await self._build_all(rows)
            self._agents = agents
            self._assets = assets
            self._fingerprints = fingerprints
            self._report = AgentAssemblyReport(
                agent_keys=tuple(assets),
                failures=failures,
                default_key=_resolve_default_key(rows, agents),
                loaded_at=datetime.now(UTC),
                fingerprints=dict(fingerprints),
            )
            self._signature = signature
            logger.info(
                "==== 智能体装配完成 | 场景={} | 默认={} | 失败={} ====",
                {key: item.label for key, item in assets.items()} or "无",
                self._report.default_key or "无",
                list(failures) or "无",
            )
            return self._report

    def agent_for(self, key: str | None = None) -> AgentGraph:
        """按调用键取已装配的图；不传键则取默认智能体。

        Args:
            key: 智能体调用键；空则用本次装配解析出的默认键。

        Returns:
            AgentGraph: 可直接 ``ainvoke`` / ``astream`` 的图。

        Raises:
            CustomException: 没有可用智能体（配置为空、全部装配失败或键不存在），503。
                不新增契约错误码：问答链把它归到「依赖不可用」，与模型整表不可用同一口径。
        """
        chosen = (key or "").strip() or self._report.default_key
        graph = self._agents.get(chosen) if chosen else None
        if graph is None:
            if chosen and chosen in self._assets:
                raise CustomException(
                    msg=f"场景 {chosen} 不装配成图：请用 AgentRuntime.scene() 取模板与模型档案",
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            raise CustomException(
                msg=(
                    f"当前没有可用智能体（{chosen or '未配置默认键'}）："
                    "配置表没有启用且装配成功的条目，详见启动日志的「智能体装配完成」一行"
                ),
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return graph

    async def scene(self, key: str) -> SceneAssets:
        """取一个场景的模板发布版与模型档案（只读快照，不建图）。

        解析、二判这类非图场景走这里，而不是各自 ``load_profile`` + ``load_version``：
        自己读库等于绕开 TTL 缓存、失败清单与失效标记，「模板改了没生效」会变成一场排查。

        Args:
            key: 场景键，见 ``app.core.agents.scenes.SCENES``。

        Returns:
            SceneAssets: 骨架、档案与 ``模板名@版本``（日志与解析步骤台账用）。

        Raises:
            SceneUnavailableError: 配置表缺这一行，或该行在装配期失败；文案指出缺什么与补数路径。
        """
        await self.ensure_loaded()
        assets = self._assets.get(key)
        if assets is not None:
            # 取用留痕：出现「模板改了没生效」时，这条能直接说明本轮用的是哪一版
            logger.info("场景取用：{} → 模板 {} / 模型 {}", key, assets.label, assets.profile.label)
            return assets
        raise unavailable_error(key, self._report.failures.get(key, ""))

    async def aclose(self) -> None:
        """清空智能体引用（关停时排在 checkpointer 连接池关闭之前）。"""
        self._agents.clear()
        self._assets.clear()
        self._fingerprints.clear()
        self._signature = None
        logger.info("==== 智能体引用已清空 ====")

    async def _build_all(
        self, rows: Sequence[AgentConfigRow]
    ) -> tuple[dict[str, AgentGraph], dict[str, SceneAssets], dict[str, str], dict[str, str]]:
        """逐行装配：单行失败只进失败清单，不影响同批其它条目。

        非图场景只解析模板与档案，不建图：调用方经 :meth:`scene` 直接用，多建一个图只会
        白占一个 checkpointer 实例，还会让「场景不能问答」这件事变得模糊。
        """
        agents: dict[str, AgentGraph] = {}
        assets: dict[str, SceneAssets] = {}
        failures: dict[str, str] = {}
        fingerprints: dict[str, str] = {}
        for row in rows:
            try:
                built, fingerprint, graph = await self._build_one(row)
            except Exception as e:  # noqa: BLE001 单行配置写错不能拖垮整批装配
                failures[row.key] = f"{type(e).__name__}: {e}"
                logger.error("智能体 {} 装配失败，已跳过（其它智能体不受影响）: {}", row.key, e)
                continue
            assets[row.key] = built
            fingerprints[row.key] = fingerprint
            if graph is not None:
                agents[row.key] = graph
        return agents, assets, failures, fingerprints

    async def _build_one(self, row: AgentConfigRow) -> tuple[SceneAssets, str, AgentGraph | None]:
        """单行装配：取模板 → 取档案 → 算指纹；图场景再取模型、命中指纹则复用实例。"""
        spec = scene_spec(row.key)
        purpose = spec.purpose if spec is not None else PURPOSE_KB_ANSWER
        wants_graph = spec.graph if spec is not None else True
        template = await self._template_loader(row.template_name, row.template_version)
        profile = await self._profile_lookup(row.model_key, purpose)
        built = SceneAssets(
            key=row.key,
            purpose=purpose,
            graph=wants_graph,
            template=template,
            profile=profile,
            model_key=row.model_key,
        )
        if not wants_graph:
            return built, _fingerprint(row, template, profile), None
        model = await self._model_lookup(row.model_key)
        fingerprint = _fingerprint(row, template, profile, model)
        cached = self._agents.get(row.key)
        if cached is not None and self._fingerprints.get(row.key) == fingerprint:
            return built, fingerprint, cached
        middleware = [resolve_middleware(name) for name in row.middleware]
        # 业务约束中间件总是挂在最后：先让配置里的中间件就位，再让本轮约束覆盖 system 文案；
        # 模型参数中间件也要在最后一层，否则它改的 ``model_settings`` 会被外层忽略
        middleware.append(dynamic_prompt(build_prompt_injector(template)))
        middleware.append(apply_model_settings)
        graph = self._agent_factory(
            model=model,
            tools=[resolve_tool(name) for name in row.tools],
            system_prompt=template.text,
            middleware=middleware,
            state_schema=AnswerAgentState,
            checkpointer=self._checkpointer(),
            name=row.key,
        )
        return built, fingerprint, graph


def compose_system_prompt(bone: str, business: str) -> str:
    """合成 system 正文：业务约束（每轮给）在前，骨架（模板发布版）在后。

    顺序与直出路径一致（业务约束 + 格式边界），这样切到智能体后模型读到的层级不变；
    业务约束为空（调用方没传）时只留骨架，不拼一个空段落。

    Args:
        bone: 模板发布版正文（骨架）。
        business: 本轮业务约束，允许为空。

    Returns:
        拼好的 system 正文。
    """
    business = (business or "").strip()
    if not business:
        return bone
    return f"{business}\n\n{bone}" if bone else business


def build_prompt_injector(template: "RenderedPrompt") -> Callable[[ModelRequest], SystemMessage]:
    """生成本轮的 system 注入器：骨架按本轮变量（语言）重渲染，再拼本轮业务约束。

    语言不能只在装配期渲染：骨架是按模板默认值定型的，而契约 #14 的语言是**每轮**的。
    这里把模板原文与默认值带进闭包，每轮按同一套渲染规则取值——不在装配层另开一条
    字符串替换逻辑，也就没有第二份格式边界。

    Args:
        template: 模板发布版（含原文与变量默认值；手工构造的空原文只能用已渲染的正文）。

    Returns:
        Callable[[ModelRequest], SystemMessage]: 可交给 ``dynamic_prompt`` 的中间件函数。
    """

    def inject_business_prompt(request: ModelRequest) -> SystemMessage:
        state = request.state or {}
        business = str(state.get("business_prompt") or "")
        language = str(state.get("language") or "")
        bone = template.render({"language": language} if language else None)
        return SystemMessage(content=compose_system_prompt(bone, business))

    return inject_business_prompt


@wrap_model_call
async def apply_model_settings(request: ModelRequest, handler: Any) -> Any:
    """把本轮 ``max_tokens`` 变成模型调用参数（请求级覆盖，不改档案也不重建图）。

    直出路径的优先级是「配置表默认 < 用途场景 < 本次调用」，#14 的
    ``options.max_output_tokens`` 就落在最内一层。智能体路径把同一个值放进状态的
    ``max_tokens``，由本中间件在下发前合进 ``model_settings``——不这样做，契约上必填
    的输出上限在切换后就会静默失效。

    Args:
        request: 中间件收到的模型请求，``state`` 里带着本轮 ``max_tokens``。
        handler: 后续调用链（最终把 ``model_settings`` 绑到模型上）。

    Returns:
        模型调用结果。
    """
    state = request.state or {}
    max_tokens = state.get("max_tokens")
    if not max_tokens:
        return await handler(request)
    return await handler(request.override(model_settings={**request.model_settings, "max_tokens": int(max_tokens)}))


def resolve_tool(name: str) -> BaseTool:
    """按名字取工具；注册表当前为空（工具接入点预留），未注册即失败并指明名字。

    Args:
        name: 配置行 ``tools_json`` 里的工具名。

    Returns:
        BaseTool: 已注册的工具对象。

    Raises:
        LookupError: 该名字没有注册——报错而不是跳过，避免「配了工具却没生效」。
    """
    tool = _TOOLS.get(name)
    if tool is None:
        raise LookupError(f"工具 {name} 未注册（当前注册表为空，属于预留接入点）")
    return tool


def resolve_middleware(name: str) -> AgentMiddleware[Any, Any]:
    """按名字取附加中间件；注册表当前为空，未注册即失败并指明名字。

    Args:
        name: 配置行 ``middleware_json`` 里的中间件名。

    Returns:
        AgentMiddleware[Any, Any]: 已注册的中间件实例。

    Raises:
        LookupError: 该名字没有注册。
    """
    middleware = _MIDDLEWARES.get(name)
    if middleware is None:
        raise LookupError(f"中间件 {name} 未注册（当前注册表为空）")
    return middleware


def _row_signature(row: AgentConfigRow) -> tuple[Any, ...]:
    """行的内容指纹：影响装配的字段一变，就必须重读模板与模型。"""
    return (
        row.key,
        row.name,
        row.model_key,
        row.template_name,
        row.template_version,
        row.tools,
        row.middleware,
        row.is_default,
    )


def _fingerprint(
    row: AgentConfigRow,
    template: "RenderedPrompt",
    profile: ModelProfile,
    model: BaseChatModel | None = None,
) -> str:
    """装配事实指纹：模型连接、模板（名称 + 版本 + 正文）、工具与中间件清单的摘要。

    ``model`` 为空表示这一行不建图（非图场景），此时用档案标识代替实例上的模型名——
    同样能反映「换了模型」。模型档案的连接字段也要入摘要：改密钥 / 端点 / 采样参数后
    重载必须重建图，不能因为模型名没变就复用持有旧连接的实例。
    """
    digest = hashlib.sha1()
    model_name = str(getattr(model, "model_name", "") or "") or profile.label
    key_digest = hashlib.sha256((profile.api_key or "").encode("utf-8")).hexdigest()[:16]
    profile_identity = json.dumps(
        [
            profile.key,
            profile.model,
            profile.provider,
            profile.base_url,
            key_digest,
            json.dumps(dict(profile.params), sort_keys=True, ensure_ascii=False, default=str),
        ],
        ensure_ascii=False,
    )
    parts = (
        row.key,
        row.model_key,
        model_name,
        profile_identity,
        template.name,
        str(template.version),
        template.text,
        json.dumps(list(row.tools), ensure_ascii=False),
        json.dumps(list(row.middleware), ensure_ascii=False),
    )
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def _resolve_default_key(rows: Sequence[AgentConfigRow], agents: dict[str, AgentGraph]) -> str | None:
    """默认键必须指向真正装配成功的条目：默认行失败时退到第一条可用的。"""
    for row in rows:
        if row.is_default and row.key in agents:
            return row.key
    return next(iter(agents), None)


async def _load_rows() -> Sequence[AgentConfigRow]:
    """默认取数：读启用的配置行并摊平成装配快照。"""
    # 延迟导入：crud → base_crud 会反向引用 core 包，顶层导入会把 core → modules → core 串成环
    from app.core.database import async_session_factory
    from app.modules.system.agent_config.crud import SystemAgentConfigCRUD

    async with async_session_factory() as session:
        rows = await SystemAgentConfigCRUD(session).list_active()
    return [
        AgentConfigRow(
            key=row.agent_key,
            name=row.agent_name,
            model_key=row.model_config_key,
            template_name=row.prompt_template_name,
            template_version=row.prompt_template_version or 0,
            tools=row.tools(),
            middleware=row.middleware(),
            is_default=bool(row.is_default),
        )
        for row in rows
    ]


async def _profile_by_key(key: str, purpose: str) -> ModelProfile:
    """模型键 + 用途 → 档案；键不在表里或已停用时 ``load_profile`` 自己抛 ``LookupError``。

    非图场景也走这条：与图场景同一口径，存量库漏补种子时表现为「场景不可用」，
    而不是带着一个注定失败的模型键去发请求。没有 env 或默认行可回落（ADR-0009）。
    """
    return await load_profile(purpose, key=key)


async def _model_by_key(key: str) -> BaseChatModel:
    """模型键 → 已装配模型；键不存在（``LookupError``）或装配期已判死（503）都抛可读原因。"""
    profile = await load_profile(PURPOSE_KB_ANSWER, key=key)
    return get_model_runtime().model_for(profile)


async def _load_template(name: str, version: int) -> "RenderedPrompt":
    """默认取模板：走提示词模板的唯一读路径（0 = 跟随发布版）。"""
    from app.modules.system.prompt_template.service import load_version

    return await load_version(name, version=version)


def _create_agent(**kwargs: Any) -> AgentGraph:
    """默认装配工厂：``langchain.agents.create_agent``（业务侧不直接 import 它）。"""
    from langchain.agents import create_agent

    return create_agent(**kwargs)


def _current_checkpointer() -> BaseCheckpointSaver:
    """默认会话后端：启动步骤建好的那一个（顺序由 ``app.startup`` 保证）。"""
    from app.core.checkpointer import get_checkpointer

    return get_checkpointer()


#: 工具与附加中间件的注册表：当前为空（工具接入点预留），接入时在这里登记即可
_TOOLS: dict[str, BaseTool] = {}
_MIDDLEWARES: dict[str, AgentMiddleware[Any, Any]] = {}


_runtime = AgentRuntime()


def get_agent_runtime() -> AgentRuntime:
    """进程级智能体运行时（启动装配、问答取图、关停清引用都走它）。"""
    return _runtime


def invalidate_agent_assembly() -> None:
    """让装配快照过期：配置（智能体行 / 模板发布态）改完后由管理端调用。

    只打标不重建：写接口此刻还在未提交事务里，而装配取数走独立 session，直接
    ``ensure_loaded()`` 会读到旧行。真正重建发生在下一次取图（或显式调
    ``POST /api/v1/system/agent-runtime/reload``）。
    """
    _runtime.invalidate()


def reset_agent_runtime() -> None:
    """换一份全新的运行时（测试用：切桩配置行后不必等重载）。"""
    global _runtime
    _runtime = AgentRuntime()


__all__ = [
    "AgentAssemblyReport",
    "AgentConfigRow",
    "AgentGraph",
    "AgentRuntime",
    "AgentStateView",
    "AnswerAgentState",
    "apply_model_settings",
    "build_prompt_injector",
    "compose_system_prompt",
    "get_agent_runtime",
    "invalidate_agent_assembly",
    "reset_agent_runtime",
    "resolve_middleware",
    "resolve_tool",
]
