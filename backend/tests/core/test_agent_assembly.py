"""智能体装配（``app.core.agents.assembly``）回归测试。

只断言外部可观察的行为：工厂收到的参数、失败清单与默认键、指纹复用，以及业务约束与
本轮语言在 system 里的落位。替身都停在进程外边界：模型、模板、装配工厂、checkpointer
全部注入，不联网、不连库、不建真模型。
"""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import status

from app.core.agents.assembly import (
    AgentConfigRow,
    AgentRuntime,
    AnswerAgentState,
    build_prompt_injector,
    compose_system_prompt,
    resolve_tool,
)
from app.core.agents.profiles import ModelProfile
from app.core.exceptions import CustomException
from app.modules.system.prompt_template.service import PromptTemplateError, RenderedPrompt


def _row(
    key: str = "kb-answer",
    *,
    model: str = "m1",
    template: str = "bone",
    version: int = 0,
    tools: tuple[str, ...] = (),
    middleware: tuple[str, ...] = (),
    is_default: bool = True,
) -> AgentConfigRow:
    """一条装配行；默认字段就是种子那条默认智能体的形状。"""
    return AgentConfigRow(
        key=key,
        name=key,
        model_key=model,
        template_name=template,
        template_version=version,
        tools=tools,
        middleware=middleware,
        is_default=is_default,
    )


class _Harness:
    """装配器的替身装置：记录工厂收到的参数，模型与模板按名字查字典。"""

    def __init__(
        self,
        rows: list[AgentConfigRow],
        *,
        templates: dict[tuple[str, int], RenderedPrompt] | None = None,
        models: dict[str, Any] | None = None,
    ) -> None:
        self.rows = rows
        self.templates: dict[tuple[str, int], RenderedPrompt] = (
            templates
            if templates is not None
            else {
                ("bone", 0): RenderedPrompt(name="bone", version=2, text="BONE"),
                ("bone", 3): RenderedPrompt(name="bone", version=3, text="BONE V3"),
            }
        )
        self.models: dict[str, Any] = models if models is not None else {"m1": SimpleNamespace(model_name="m1")}
        self.profile_overrides: dict[str, dict[str, Any]] = {}
        self.checkpointer = object()
        self.captured: list[dict[str, Any]] = []
        self.template_calls: list[tuple[str, int]] = []
        self.runtime = AgentRuntime(
            rows_provider=self._rows,
            model_lookup=self._model,
            profile_lookup=self._profile,
            template_loader=self._template,
            agent_factory=self._factory,
            checkpointer=lambda: self.checkpointer,
        )

    async def _rows(self) -> list[AgentConfigRow]:
        return self.rows

    async def _profile(self, key: str, purpose: str) -> ModelProfile:
        if key not in self.models:
            raise LookupError(f"模型配置键 {key} 不存在或未启用")
        return ModelProfile(
            purpose=purpose,
            key=key,
            model=key,
            **self.profile_overrides.get(key, {}),
        )

    async def _model(self, key: str) -> Any:
        if key not in self.models:
            raise LookupError(f"模型配置键 {key} 不存在或未启用")
        return self.models[key]

    async def _template(self, name: str, version: int) -> RenderedPrompt:
        self.template_calls.append((name, version))
        template = self.templates.get((name, version))
        if template is None:
            raise PromptTemplateError(f"提示词模板 {name} 未发布")
        return template

    def _factory(self, **kwargs: Any) -> Any:
        self.captured.append(kwargs)
        return SimpleNamespace(name=kwargs["name"])


async def test_assembly_passes_model_template_and_checkpointer() -> None:
    """装配把「模型 / 骨架 / 空工具 / checkpointer / 状态 schema」原样交给工厂。"""
    harness = _Harness([_row()])

    report = await harness.runtime.ensure_loaded()

    assert report.agent_keys == ("kb-answer",)
    assert report.default_key == "kb-answer"
    assert report.failures == {}
    assert report.fingerprints
    passed = harness.captured[0]
    assert passed["model"] is harness.models["m1"]
    assert passed["system_prompt"] == "BONE"
    # 工具接入点当前为空：检索仍在图外预先完成
    assert passed["tools"] == []
    assert passed["checkpointer"] is harness.checkpointer
    assert passed["state_schema"] is AnswerAgentState
    assert passed["name"] == "kb-answer"
    # 两个内置中间件固定挂在最后：业务约束进 system，本轮参数进模型调用（配置里没有附加项）
    assert [type(item).__name__ for item in passed["middleware"]] == [
        "inject_business_prompt",
        "apply_model_settings",
    ]


async def test_template_version_is_passed_to_loader() -> None:
    """配置里钉选的模板版本原样传给模板读取（0 = 跟随发布版）。"""
    harness = _Harness([_row(version=3)])

    await harness.runtime.ensure_loaded()

    assert harness.template_calls == [("bone", 3)]
    assert harness.captured[0]["system_prompt"] == "BONE V3"


async def test_row_failure_is_isolated() -> None:
    """单条装配失败只进失败清单；同批其它条目照常可用，默认键退到可用那条。"""
    harness = _Harness(
        [_row("broken", model="missing", is_default=True), _row("ok", is_default=False)],
    )

    report = await harness.runtime.ensure_loaded()

    assert report.agent_keys == ("ok",)
    assert "broken" in report.failures
    assert "missing" in report.failures["broken"]
    assert report.default_key == "ok"
    assert [passed["name"] for passed in harness.captured] == ["ok"]


async def test_unregistered_tool_fails_only_that_row() -> None:
    """写了未注册的工具名不该静默忽略：该行失败并指明名字。"""
    harness = _Harness([_row("with-tool", tools=("kb_search",), is_default=False), _row("plain")])

    report = await harness.runtime.ensure_loaded()

    assert report.agent_keys == ("plain",)
    assert "kb_search" in report.failures["with-tool"]
    with pytest.raises(LookupError, match="kb_search"):
        resolve_tool("kb_search")


async def test_no_ready_agent_raises_service_unavailable() -> None:
    """整批无可用条目时取智能体给出可读 503（不新增契约错误码）。"""
    harness = _Harness([])

    report = await harness.runtime.ensure_loaded()

    assert report.agent_keys == ()
    with pytest.raises(CustomException) as excinfo:
        harness.runtime.agent_for()
    assert excinfo.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "没有可用智能体" in excinfo.value.msg


async def test_fingerprint_reuse_skips_factory_and_rebuilds_on_template_change() -> None:
    """模型 / 模板 / 工具都没变时复用实例；模板一变（重载后）只重建受影响的条目。"""
    harness = _Harness([_row()])

    first = await harness.runtime.ensure_loaded()
    second = await harness.runtime.ensure_loaded()
    assert len(harness.captured) == 1
    assert first.fingerprints == second.fingerprints

    harness.templates[("bone", 0)] = RenderedPrompt(name="bone", version=2, text="BONE CHANGED")
    harness.runtime.invalidate()
    third = await harness.runtime.ensure_loaded()

    assert len(harness.captured) == 2
    assert third.fingerprints["kb-answer"] != first.fingerprints["kb-answer"]
    assert harness.captured[1]["system_prompt"] == "BONE CHANGED"


async def test_fingerprint_rebuilds_graph_when_model_connection_changes() -> None:
    """模型名不变、只改端点或密钥：重载必须重建图，不能复用持有旧连接的实例。"""
    harness = _Harness([_row()])
    first = await harness.runtime.ensure_loaded()
    assert len(harness.captured) == 1

    replacement = SimpleNamespace(model_name="m1")
    harness.models["m1"] = replacement
    harness.profile_overrides["m1"] = {
        "base_url": "https://new-gateway.example/v1",
        "api_key": "sk-new-key",
    }
    harness.runtime.invalidate()
    second = await harness.runtime.ensure_loaded()

    assert len(harness.captured) == 2
    assert second.fingerprints["kb-answer"] != first.fingerprints["kb-answer"]
    assert harness.captured[1]["model"] is replacement


def test_compose_system_prompt_keeps_business_first() -> None:
    """业务约束在前、骨架在后（层级与直出路径一致）；业务为空时只留骨架。"""
    assert compose_system_prompt("BONE", "  BIZ  ") == "BIZ\n\nBONE"
    assert compose_system_prompt("BONE", "   ") == "BONE"
    assert compose_system_prompt("", "BIZ") == "BIZ"


def test_prompt_injector_renders_the_turn_language() -> None:
    """本轮语言进模板的 ``{{language}}``：骨架按请求重渲染，业务约束仍排在前面。"""
    template = RenderedPrompt(
        name="kb_answer_system",
        version=2,
        text="回答要求：使用中文。",
        template="回答要求：使用{{language}}。",
        variables={"language": "中文"},
    )
    inject = build_prompt_injector(template)

    english = inject(SimpleNamespace(state={"business_prompt": "只依据资料", "language": "English"}))
    assert english.content == "只依据资料\n\n回答要求：使用English。", "契约 #14 的语言不能止于透传"

    default = inject(SimpleNamespace(state={"business_prompt": ""}))
    assert default.content == "回答要求：使用中文。", "没给语言就用模板默认值"
