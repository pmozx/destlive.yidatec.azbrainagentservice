"""进程级会话后端（``app.core.checkpointer``）回归测试。

只断言外部可观察的东西：后端类型、降级原因、thread 清理结果。真实建连不在单测范围
（需要库与 psycopg 事件循环），降级分支靠注入判据覆盖。
"""

from langgraph.checkpoint.memory import InMemorySaver

from app.config.setting import settings
from app.core.checkpointer import (
    CheckpointerFactory,
    CheckpointerHandle,
    checkpoint_dsn,
    checkpointer_backend,
    forget_session_threads,
    forget_threads,
    setup_checkpointer,
    teardown_checkpointer,
    thread_id_for_session,
)


async def test_non_postgres_degrades_to_memory() -> None:
    """非 PostgreSQL 部署没有可用的 psycopg 连接，直接退内存版并说明原因。"""
    handle = await CheckpointerFactory(database_type="sqlite").create()
    assert handle.backend == "memory"
    assert isinstance(handle.checkpointer, InMemorySaver)
    assert "sqlite" in (handle.reason or "")


async def test_unsupported_loop_degrades_with_actionable_reason() -> None:
    """Proactor 循环上 psycopg 异步建连必失败：提前判掉，且原因里给启动方式。"""
    handle = await CheckpointerFactory(database_type="postgres", loop_supported=lambda: False).create()
    assert handle.backend == "memory"
    assert "ProactorEventLoop" in (handle.reason or "")


async def test_broken_postgres_factory_degrades() -> None:
    """建池 / 建表 / 迁移失败只降级，不把启动打挂。"""

    async def boom() -> CheckpointerHandle:
        raise RuntimeError("create table 失败")

    handle = await CheckpointerFactory(
        database_type="postgres", loop_supported=lambda: True, postgres_factory=boom
    ).create()
    assert handle.backend == "memory"
    assert "create table 失败" in (handle.reason or "")


async def test_switch_off_skips_postgres_factory() -> None:
    """开关关闭时不该有任何建连动作。"""

    async def boom() -> CheckpointerHandle:
        raise AssertionError("开关关闭时不该尝试建连")

    handle = await CheckpointerFactory(enabled=False, database_type="postgres", postgres_factory=boom).create()
    assert handle.backend == "memory"


async def test_postgres_branch_returns_persistent_handle() -> None:
    """三条判据都通过时，原样返回持久化句柄。"""
    sentinel = CheckpointerHandle(checkpointer=InMemorySaver(), backend="postgres")

    async def factory() -> CheckpointerHandle:
        return sentinel

    handle = await CheckpointerFactory(
        database_type="postgres", loop_supported=lambda: True, postgres_factory=factory
    ).create()
    assert handle is sentinel
    assert handle.backend == "postgres"


async def test_delete_thread_without_deleter_reports_failure() -> None:
    """后端不支持 ``adelete_thread`` 时返回 False，调用方照常完成业务删除。"""
    handle = CheckpointerHandle(checkpointer=object(), backend="memory")
    assert await handle.delete_thread("t1") is False


async def test_delete_thread_swallows_errors() -> None:
    """清理报错只记日志：业务删除已提交，不能回滚。"""

    class Broken(InMemorySaver):
        async def adelete_thread(self, thread_id: str) -> None:
            raise RuntimeError("库断了")

    handle = CheckpointerHandle(checkpointer=Broken(), backend="postgres")
    assert await handle.delete_thread("t1") is False


async def test_delete_thread_success() -> None:
    """内存版也实现了 ``adelete_thread``，成功时返回 True。"""
    handle = CheckpointerHandle(checkpointer=InMemorySaver(), backend="postgres")
    assert await handle.delete_thread("t1") is True


async def test_handle_close_is_idempotent() -> None:
    """关闭动作重复调用只关一次池。"""

    class FakePool:
        closed = 0

        async def close(self) -> None:
            FakePool.closed += 1

    handle = CheckpointerHandle(checkpointer=InMemorySaver(), backend="postgres", pool=FakePool())
    await handle.aclose()
    await handle.aclose()
    assert FakePool.closed == 1


async def test_forget_threads_before_setup_is_noop() -> None:
    """未初始化时清上下文是无害的空操作（脚本 / 单测里常见）。"""
    await teardown_checkpointer()
    assert await forget_threads(["a", "b"]) == 0


async def test_setup_records_backend_and_teardown_resets() -> None:
    """后端类型可被读取；关停后回到 uninitialized。"""
    await setup_checkpointer(CheckpointerFactory(enabled=False))
    assert checkpointer_backend() == "memory"
    await teardown_checkpointer()
    assert checkpointer_backend() == "uninitialized"


def test_checkpoint_dsn_strips_sqlalchemy_driver(monkeypatch) -> None:
    """业务 DSN 带 SQLAlchemy 驱动后缀，psycopg 不认，必须换掉。"""
    monkeypatch.setattr(
        type(settings),
        "async_db_url",
        property(lambda self: "postgresql+asyncpg://u:p@h:5432/db"),
    )
    assert checkpoint_dsn() == "postgresql://u:p@h:5432/db"


def test_thread_id_keeps_session_id() -> None:
    """thread 标识与会话 ID 一一对应（命名空间留空）。"""
    assert thread_id_for_session(" s-1 ") == "s-1"


def test_thread_id_appends_epoch_after_the_first() -> None:
    """预算重开出的 thread 是连续序号：``:2`` 起，首条不加后缀。"""
    assert thread_id_for_session("s-1", 1) == "s-1"
    assert thread_id_for_session("s-1", 2) == "s-1:2"


class _FakeSaver:
    """最小 checkpointer：只有「读状态」与「删 thread」，用来验证多 thread 清理。"""

    def __init__(self, existing: set[str]) -> None:
        self.existing = set(existing)
        self.deleted: list[str] = []

    async def aget_state(self, config: dict) -> object:
        thread_id = config["configurable"]["thread_id"]
        values = {"messages": [object()]} if thread_id in self.existing else {}
        return type("State", (), {"values": values})()

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)
        self.existing.discard(thread_id)


async def test_forget_session_threads_clears_every_epoch() -> None:
    """清整个会话：重开出的 ``:2`` 也要清，遇到空 thread 就停。"""
    saver = _FakeSaver({"s-1", "s-1:2"})

    async def factory() -> CheckpointerHandle:
        return CheckpointerHandle(checkpointer=saver, backend="postgres")  # type: ignore[arg-type]

    await setup_checkpointer(
        CheckpointerFactory(database_type="postgres", loop_supported=lambda: True, postgres_factory=factory)
    )
    try:
        assert await forget_session_threads("s-1") == 2
    finally:
        await teardown_checkpointer()
    assert saver.deleted == ["s-1", "s-1:2"], "第一个必定清，空 thread 后不再继续探测"


async def test_forget_session_threads_before_setup_is_noop() -> None:
    """未初始化时清理会话上下文也是空操作（内存版重启后就是这种形态）。"""
    await teardown_checkpointer()
    assert await forget_session_threads("s-1") == 0
