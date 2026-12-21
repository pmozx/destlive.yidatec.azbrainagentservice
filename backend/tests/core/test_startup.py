"""启动 / 关停步骤表（``app.startup``）回归测试。

两层：假表验执行器四种语义（guard / self / fatal / 关停不可中止），真表验顺序快照——
顺序是 C1 唯一的隐式契约，挪动一行就该有人回来读模块 docstring 里的七条硬约束。
"""

import pytest

from app.bootstrap import MODULE_BOOTSTRAPS
from app.startup import (
    SHUTDOWN_STEPS,
    STARTUP_STEPS,
    Step,
    StepError,
    run_shutdown,
    run_startup,
)


def _recorder(seen: list[str], name: str) -> Step:
    """造一条成功步骤：执行时记下名字。"""

    async def run() -> None:
        seen.append(name)

    return Step(name, run)


def _exploder(name: str, on_error: StepError) -> Step:
    """造一条必然失败的步骤。"""

    async def run() -> None:
        raise RuntimeError(f"{name} 炸了")

    return Step(name, run, on_error)


async def test_guard_failure_does_not_stop_later_steps() -> None:
    """``guard`` 步骤失败后继续执行后续步骤。"""
    seen: list[str] = []
    await run_startup([_exploder("会失败", "guard"), _recorder(seen, "之后")])
    assert seen == ["之后"]


async def test_self_failure_does_not_stop_later_steps() -> None:
    """``self`` 步骤失败同样继续——执行器只是不重复报错，不是不兜。"""
    seen: list[str] = []
    await run_startup([_exploder("会被调函数兜住", "self"), _recorder(seen, "之后")])
    assert seen == ["之后"]


async def test_fatal_failure_aborts_startup() -> None:
    """``fatal`` 步骤失败直接上抛，后续步骤不再执行。"""
    seen: list[str] = []
    with pytest.raises(RuntimeError, match="会致命"):
        await run_startup([_exploder("会致命", "fatal"), _recorder(seen, "不该执行")])
    assert seen == []


async def test_shutdown_never_aborts_even_if_marked_fatal() -> None:
    """关停阶段抛异常没有接收方：哪怕标成 ``fatal`` 也要继续跑完连接释放。"""
    seen: list[str] = []
    await run_shutdown([_exploder("标错的致命", "fatal"), _recorder(seen, "释放连接")])
    assert seen == ["释放连接"]


def test_startup_step_order_is_pinned() -> None:
    """启动步骤的名字与顺序即契约；改动它请先读 ``app/startup.py`` 的七条硬约束。"""
    assert [step.name for step in STARTUP_STEPS] == [
        "AI 链路追踪配置",
        "pgvector 扩展",
        "pg_trgm 扩展",
        "表结构",
        "会话持久化",
        "模型配置与装配",
        "关键词 GIN 索引",
        "接口审计过期清理",
        "中断解析任务改判",
        "中断质检任务续跑",
        "MinerU 解析器",
        "LibreOffice 探测",
        "对象存储桶",
        "契约 /v1 台账清理",
        "CTI 目录预加载",
        "种子数据",
        "智能体装配",
    ]


def test_shutdown_step_order_is_pinned() -> None:
    """关停顺序即契约：审计落库必须在连接池释放之前。"""
    assert [step.name for step in SHUTDOWN_STEPS] == [
        "在途审计日志落库",
        "智能体引用释放",
        "会话持久化释放",
        "取消 CTI 目录刷新",
        "出站客户端关闭",
        "数据库连接池释放",
    ]


def test_module_bootstrap_order_is_pinned() -> None:
    """域建表顺序即契约：kb（pgvector 表）在前，voice 重建后重新登记在列。"""
    assert [module for module, _ in MODULE_BOOTSTRAPS] == ["kb", "system", "voice"]
