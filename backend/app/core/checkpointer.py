"""进程级会话后端：LangGraph checkpointer（持久化优先，降级必可见）。

`InMemorySaver` 只活在进程内存里：重启即失，多副本之间也不共享。所以只要条件允许就用
``AsyncPostgresSaver``——它复用业务库，``setup()`` 幂等建出 ``checkpoint*`` 四张表并跑迁移，
重复启动没有副作用。

**降级条件（四条，任一成立就退内存版）**：

1. 开关关闭（``AGENT_CHECKPOINT_ENABLE=false``）——运维意图，只打 info；
2. 数据库不是 PostgreSQL（sqlite / mysql 没有可用的 psycopg 连接）；
3. 当前事件循环是 Windows 的 ``ProactorEventLoop``（psycopg 异步模式直接拒绝）；
4. 建池 / 建表 / 迁移失败。

**与 py03_langchain 的三处刻意差异**：

- 降级打 ``error`` 而不是 ``warning``：会话没持久化是当天要有人知道的事，不是提示；
- 当前后端类型可被读取（``checkpointer_backend()``）：目前由测试与排障脚本消费，接入只读接口时也用它，不必翻日志才知道自己在哪个后端；
- 事件循环由应用显式提供（见 ``app.core.loops``），不依赖 ``--reload`` 的副作用。

四张表的命名例外（不带 ``sbp_ai_`` 前缀、落 ``public``）见 ADR-0006。
"""

import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from app.common.enums import DatabaseTypeEnum
from app.config.setting import settings
from app.core.logger import logger

if TYPE_CHECKING:  # 只有持久化分支才需要它，降级部署不必为导入期依赖付代价
    from psycopg_pool import AsyncConnectionPool

#: 当前会话后端：``uninitialized`` 表示启动步骤还没跑（测试与脚本里会看到）
CheckpointerBackend = Literal["postgres", "memory", "uninitialized"]


@dataclass(slots=True)
class CheckpointerHandle:
    """checkpointer 与它背后的连接池：关闭时先收连接，再丢引用。

    ``checkpointer`` 自身没有 ``close()``，连接由池持有，因此关闭动作只关池；
    ``pool`` 为 ``None`` 表示内存版（没有连接可关）。
    """

    checkpointer: BaseCheckpointSaver
    backend: Literal["postgres", "memory"]
    pool: "AsyncConnectionPool | None" = None
    reason: str | None = None

    async def aclose(self) -> None:
        """关闭连接池（幂等：第二次调用什么也不做）。"""
        if self.pool is None:
            return
        pool, self.pool = self.pool, None
        await pool.close()
        logger.info("==== checkpointer 连接池已关闭 ====")

    async def delete_thread(self, thread_id: str) -> bool:
        """清掉一个 thread 的全部 checkpoint，成功返回 ``True``。

        Args:
            thread_id: 会话对应的模型上下文标识。

        Returns:
            bool: 真清掉了才是 ``True``；后端不支持或清理报错都是 ``False``。
        """
        deleter = getattr(self.checkpointer, "adelete_thread", None)
        if deleter is None:
            logger.warning("checkpointer 不支持 adelete_thread，thread {} 的上下文未清理", thread_id)
            return False
        try:
            await deleter(thread_id)
        except Exception as e:  # noqa: BLE001 清理失败不能回滚已提交的业务删除
            logger.error("清理 checkpointer thread {} 失败（业务删除已提交）: {}", thread_id, e)
            return False
        return True

    async def has_state(self, thread_id: str) -> bool:
        """该 thread 是否已经有累积状态（用来逐个探测预算重开出的 thread）。

        Args:
            thread_id: 待探测的 thread 标识。

        Returns:
            bool: 后端读不到状态或读取报错都当作「没有」，让调用方按空 thread 处理——
                宁可多清一次，也不要漏掉一份还能被读到的模型上下文。
        """
        getter = getattr(self.checkpointer, "aget_state", None)
        if getter is None:
            return False
        try:
            state = await getter({"configurable": {"thread_id": thread_id}})
        except Exception as e:  # noqa: BLE001 探测失败只影响清理条数，不该打断业务删除
            logger.warning("探测 checkpointer thread {} 失败: {}", thread_id, e)
            return False
        return bool(getattr(state, "values", None))


class CheckpointerFactory:
    """按部署条件创建会话后端：能持久化就持久化，否则降级内存版。

    四个判定输入都可注入，降级分支因此不用改全局配置、也不用伪造事件循环：

    - ``enabled``：默认取开关配置；
    - ``database_type``：默认取 ``settings.DATABASE_TYPE``；
    - ``loop_supported``：默认做真实的 psycopg 循环探测；
    - ``postgres_factory``：持久化后端的建连动作，默认 :meth:`_postgres`。
    """

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        database_type: str | None = None,
        loop_supported: Callable[[], bool] | None = None,
        postgres_factory: Callable[[], Awaitable[CheckpointerHandle]] | None = None,
    ) -> None:
        self._enabled = enabled
        self._database_type = database_type
        self._loop_supported = loop_supported or _psycopg_supported_loop
        self._postgres_factory = postgres_factory or self._postgres

    async def create(self) -> CheckpointerHandle:
        """创建 checkpointer 并完成建表；拿不到持久化后端时降级为内存版。

        Returns:
            CheckpointerHandle: 一定可用；``backend`` 与 ``reason`` 说明它是哪个形态。
        """
        enabled = settings.AGENT_CHECKPOINT_ENABLE if self._enabled is None else self._enabled
        if not enabled:
            return self._in_memory("开关 AGENT_CHECKPOINT_ENABLE=false", level="info")

        database_type = self._database_type or settings.DATABASE_TYPE
        if database_type != DatabaseTypeEnum.POSTGRES.value:
            return self._in_memory(f"数据库类型为 {database_type}，没有可用的 AsyncPostgresSaver")

        if not self._loop_supported():
            return self._in_memory(
                "当前事件循环是 Windows 的 ProactorEventLoop，psycopg 异步模式不支持；"
                "请用 `python main.py`（已注入 Selector 工厂）或显式 "
                "`uvicorn app:create_app --loop app.core.loops:asyncio_loop_factory` 启动"
            )

        try:
            return await self._postgres_factory()
        except Exception as e:  # noqa: BLE001 建连/建表/迁移失败只降级：会话不持久不等于服务不可用
            return self._in_memory(f"AsyncPostgresSaver 初始化失败（{type(e).__name__}: {e}）")

    @staticmethod
    async def _postgres() -> CheckpointerHandle:
        """建连接池 → ``setup()``（建表 + 迁移）；任一环节失败都要把池收掉再抛。"""
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool

        timeout = settings.AGENT_CHECKPOINT_TIMEOUT
        pool = AsyncConnectionPool(
            conninfo=checkpoint_dsn(),
            min_size=1,
            max_size=settings.AGENT_CHECKPOINT_POOL_SIZE,
            timeout=timeout,
            open=False,
            # autocommit + prepare_threshold=0 是官方 setup() 的要求：否则建表与迁移语句
            # 会卡在隐式事务里，表现为启动悬挂
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        try:
            await pool.open(wait=True, timeout=timeout)
            checkpointer = AsyncPostgresSaver(pool)
            await checkpointer.setup()
        except BaseException:
            # 建连或 setup 失败必须收池，否则这段连接泄漏到进程退出
            await pool.close()
            raise
        logger.info("==== 持久化 checkpointer 就绪（AsyncPostgresSaver） ====")
        return CheckpointerHandle(checkpointer=checkpointer, backend="postgres", pool=pool)

    @staticmethod
    def _in_memory(reason: str, *, level: Literal["error", "info"] = "error") -> CheckpointerHandle:
        """降级实现：会话只在本进程内有效（重启 / 多副本切换会丢历史）。

        Args:
            reason: 降级原因，会原样进日志与 ``CheckpointerHandle.reason``。
            level: 开关关闭是运维意图打 info，其余失败一律打 error。
        """
        if level == "info":
            logger.info("==== 会话持久化已关闭（{}）：会话只在本进程内存里 ====", reason)
        else:
            logger.error(
                "❌ 会话持久化不可用，已降级为内存版（{}）；多轮仍可答，但重启 / 多副本会丢历史",
                reason,
            )
        return CheckpointerHandle(checkpointer=InMemorySaver(), backend="memory", reason=reason)


def _psycopg_supported_loop() -> bool:
    """当前事件循环能否跑 psycopg 的异步连接（Windows 的 Proactor 不能）。

    Returns:
        bool: 非 Windows 一律 ``True``；Windows 上只有非 Proactor 才是 ``True``。
    """
    if sys.platform != "win32":
        return True
    import asyncio

    return not isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop)


def checkpoint_dsn() -> str:
    """把业务 DSN 换成 psycopg 能吃的写法（去掉 SQLAlchemy 的驱动后缀）。

    Returns:
        str: 与业务库同源的 ``postgresql://`` 连接串；不是 PostgreSQL 时原样返回。
    """
    url = settings.async_db_url
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


_handle: CheckpointerHandle | None = None
_factory = CheckpointerFactory()

#: 未初始化时取到的兜底后端：让调用方少写一个 ``None`` 判断，行为退化为内存版
_fallback = InMemorySaver()


async def setup_checkpointer(factory: CheckpointerFactory | None = None) -> None:
    """启动期建好会话后端；任何失败都降级，不抛出。

    Args:
        factory: 判定输入可注入的工厂，测试用它覆盖降级分支；默认用进程级工厂。
    """
    global _handle
    _handle = await (factory or _factory).create()


async def teardown_checkpointer() -> None:
    """关停期释放 checkpointer 连接池（内存版无连接，调用是幂等的）。"""
    global _handle
    handle, _handle = _handle, None
    if handle is not None:
        await handle.aclose()


def get_checkpointer() -> BaseCheckpointSaver:
    """取当前 checkpointer；启动步骤没跑过时返回内存版兜底。

    Returns:
        BaseCheckpointSaver: 进程级实例，业务侧不要缓存它的引用。
    """
    return _handle.checkpointer if _handle is not None else _fallback


def get_checkpointer_handle() -> CheckpointerHandle | None:
    """取当前句柄（含 backend 与降级原因），未初始化时返回 ``None``。"""
    return _handle


def checkpointer_backend() -> CheckpointerBackend:
    """当前会话后端类型，供启动表征与只读接口展示。"""
    return _handle.backend if _handle is not None else "uninitialized"


#: 预算重开 thread 的代号上限：超过它就继续复用最后一个 thread（见 ADR-0007）
MAX_THREAD_EPOCHS = 32


def thread_id_for_session(session_id: str, epoch: int = 1) -> str:
    """会话 ID → 模型上下文的 thread 标识（命名空间留空，一个会话一个 thread）。

    ``epoch`` 是「超历史字符预算后重开」的代号：1 是首条 thread，之后依次是
    ``<session>:2`` / ``<session>:3``…… 写上下文与清上下文必须走这一个函数，
    否则清理会漏掉重开出来的那一批。

    Args:
        session_id: 业务会话 ID。
        epoch: thread 代号，从 1 起。
    """
    base = session_id.strip()
    return base if epoch <= 1 else f"{base}:{epoch}"


async def forget_session_threads(session_id: str) -> int:
    """清掉一个会话的全部 thread：第一条必定清，之后逐个探测到空为止。

    重开的 thread 是连续的（``:2`` / ``:3``……），所以遇到空 thread 就可以停：
    后面的代号一定还没被用过。探测报错按「空」处理，宁可少清也不再纠缠。

    Args:
        session_id: 业务会话 ID。

    Returns:
        int: 真正清理成功的条数。
    """
    if _handle is None:
        return 0
    cleaned = 0
    for epoch in range(1, MAX_THREAD_EPOCHS + 1):
        thread_id = thread_id_for_session(session_id, epoch)
        if epoch > 1 and not await _handle.has_state(thread_id):
            break
        if await _handle.delete_thread(thread_id):
            cleaned += 1
    return cleaned


async def forget_threads(thread_ids: Sequence[str]) -> int:
    """清掉若干会话的模型上下文（删除 / 清空会话时调用）。

    尽力而为：未初始化、后端不支持、清理报错都只记日志——业务删除已经提交，
    不能因为模型上下文没清掉就回滚。

    Args:
        thread_ids: 会话对应的 thread 标识；空序列直接返回 0。

    Returns:
        int: 真正清理成功的条数。
    """
    if _handle is None or not thread_ids:
        return 0
    cleaned = 0
    for thread_id in thread_ids:
        if await _handle.delete_thread(thread_id):
            cleaned += 1
    return cleaned


__all__ = [
    "CheckpointerBackend",
    "CheckpointerFactory",
    "CheckpointerHandle",
    "MAX_THREAD_EPOCHS",
    "checkpoint_dsn",
    "checkpointer_backend",
    "forget_session_threads",
    "forget_threads",
    "get_checkpointer",
    "get_checkpointer_handle",
    "setup_checkpointer",
    "teardown_checkpointer",
    "thread_id_for_session",
]
