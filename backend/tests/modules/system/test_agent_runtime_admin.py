"""装配快照接口（系统管理 → 智能体配置页顶部）：路由登记 + 快照口径的回归测试。

守住四条：

1. **``GET`` 不重建**：只读内存 + 库里的行，页面轮询不应反复重装配；
2. **``POST /reload`` 先打标再重建**：行内容没变也要按当前库重建一次；
3. **``consistent`` 比键集合**：启用行没有全部变成可用键（含装配失败）即为假；
4. **``pending_reload`` 管键集合看不出来的滞后**：保存过配置 / 发布过模板但还没重载时为真。

不连数据库、不碰真实运行时：CRUD 与运行时都是替身。
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app import create_app
from app.core.agents.assembly import AgentAssemblyReport
from app.modules.system.agent_config.model import SystemAgentConfigModel
from app.modules.system.agent_runtime import service as service_module
from app.modules.system.agent_runtime.service import AgentRuntimeService

AGENT_RUNTIME_PATHS: dict[str, set[str]] = {
    "/api/v1/system/agent-runtime": {"get"},
    "/api/v1/system/agent-runtime/reload": {"post"},
}


def _agent(id: int, agent_key: str, **overrides: Any) -> SystemAgentConfigModel:
    """一行配置（不落库）：快照只关心键、启用态与引用。"""
    row = SystemAgentConfigModel(
        agent_key=agent_key,
        agent_name=agent_key,
        model_config_key="kb-answer",
        prompt_template_name="kb-answer",
        prompt_template_version=0,
        tools_json=[],
        middleware_json=[],
        description="",
        enabled=True,
        is_default=False,
        sort=0,
    )
    row.id = id
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


class _FakeAgentCRUD:
    """替身配置 CRUD：只提供全量行。"""

    def __init__(self, db: Any, rows: list[SystemAgentConfigModel] | None = None) -> None:
        self.db = db
        self.rows = rows or []

    async def get_list(self, query: Any = None, *, order_by: Any = None, **kwargs: Any) -> list[SystemAgentConfigModel]:
        return list(self.rows)


class _FakeRuntime:
    """替身装配运行时：报告只读，``ensure_loaded`` 记录调用并把过期标记清掉。"""

    def __init__(self, report: AgentAssemblyReport, *, stale: bool = False) -> None:
        self.report = report
        self.stale = stale
        self.reloads = 0

    async def ensure_loaded(self) -> AgentAssemblyReport:
        self.reloads += 1
        self.stale = False
        return self.report


def _report(**overrides: Any) -> AgentAssemblyReport:
    data = {
        "agent_keys": ("kb-answer",),
        "failures": {},
        "default_key": "kb-answer",
        "loaded_at": datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
        "fingerprints": {"kb-answer": "abc123"},
    }
    data.update(overrides)
    return AgentAssemblyReport(**data)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """把 CRUD、运行时与失效钩子换成替身。"""
    runtime = _FakeRuntime(_report())
    agents = _FakeAgentCRUD(db=object(), rows=[_agent(1, "kb-answer")])
    invalidations: list[int] = []
    model_invalidations: list[int] = []
    monkeypatch.setattr(service_module, "SystemAgentConfigCRUD", lambda db: agents)
    monkeypatch.setattr(service_module, "get_agent_runtime", lambda: runtime)
    monkeypatch.setattr(service_module, "invalidate_agent_assembly", lambda: invalidations.append(1))
    monkeypatch.setattr(service_module, "invalidate_model_config_cache", lambda: model_invalidations.append(1))
    return SimpleNamespace(
        runtime=runtime,
        agents=agents,
        invalidations=invalidations,
        model_invalidations=model_invalidations,
    )


def test_routes_are_registered() -> None:
    """快照与重载两个接口都挂在 /api/v1/system/agent-runtime 下。"""
    paths = create_app().openapi()["paths"]
    for path, methods in AGENT_RUNTIME_PATHS.items():
        assert path in paths, f"缺少路由：{path}"
        assert methods <= set(paths[path]), f"{path} 的方法不全：{paths[path]}"


async def test_snapshot_reports_consistent_when_keys_match(env: SimpleNamespace) -> None:
    """可用键与启用行一致、没有失败：页面顶部应显示「已生效」。"""
    result = await AgentRuntimeService(db=object()).snapshot()

    assert result.consistent is True
    assert result.agent_keys == ["kb-answer"]
    assert result.default_key == "kb-answer"
    assert result.rows[0].built is True
    assert result.rows[0].failure == ""
    assert env.runtime.reloads == 0, "GET 只读内存，不能触发重建"


async def test_snapshot_marks_failed_row_and_inconsistency(env: SimpleNamespace) -> None:
    """启用行装配失败：键集合对不上，失败原因要挂在对应行上（页面能直接显示）。"""
    env.runtime.report = _report(agent_keys=(), failures={"kb-answer": "PromptTemplateError: 未发布"})
    env.agents.rows = [_agent(1, "kb-answer"), _agent(2, "kb-answer-off", enabled=False)]

    result = await AgentRuntimeService(db=object()).snapshot()

    assert result.consistent is False
    assert result.rows[0].built is False
    assert "未发布" in result.rows[0].failure
    assert result.rows[1].built is False, "停用行本来就不参与装配"
    assert result.rows[1].enabled is False


async def test_snapshot_flags_pending_reload_after_config_write(env: SimpleNamespace) -> None:
    """保存过配置 / 发布过模板但还没重载：``pending_reload`` 为真（键集合可能完全没变）。"""
    env.runtime.stale = True

    result = await AgentRuntimeService(db=object()).snapshot()

    assert result.pending_reload is True
    assert result.consistent is True, "键集合一致不代表模板内容已生效"


async def test_snapshot_ignores_stale_flag_before_first_assembly(env: SimpleNamespace) -> None:
    """从未装配过时不算「待重载」：那是「还没装配」，两种提示不能混。"""
    env.runtime.report = _report(agent_keys=(), default_key=None, loaded_at=None, fingerprints={})
    env.runtime.stale = True

    result = await AgentRuntimeService(db=object()).snapshot()

    assert result.loaded_at is None
    assert result.pending_reload is False


async def test_reload_invalidates_then_rebuilds(env: SimpleNamespace) -> None:
    """重载 = 先打标过期再 ``ensure_loaded``：行内容没变也要按当前库重建一次。"""
    env.runtime.stale = True

    result = await AgentRuntimeService(db=object()).reload()

    assert env.invalidations == [1]
    assert env.model_invalidations == [1], "重载也要让模型配置快照过期，读取最新密钥/地址"
    assert env.runtime.reloads == 1
    assert result.pending_reload is False
    assert result.agent_keys == ["kb-answer"]
