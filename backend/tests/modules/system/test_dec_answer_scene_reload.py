"""dec-answer 话术场景种子与装配重载可用回归。

- 种子行完整且可渲染中文；
- 装配快照从「缺 dec-answer 行」到「补行后重载」：重载前取场景报 503 场景未登记，
  重载后 ``scene("dec-answer")`` 返回模板骨架（可渲染中文）与 ``dec_answer`` 模型档案。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.config.path_conf import SCRIPT_DIR
from app.core.agents import (
    PURPOSE_DEC_ANSWER,
    SCENE_DEC_ANSWER,
    AgentConfigRow,
    AgentRuntime,
    ModelProfile,
    SceneUnavailableError,
)
from app.modules.system.prompt_template.service import RenderedPrompt, render_template

AGENT_SEED = "sbp_ai_system_agent_config.json"
TEMPLATE_SEED = "sbp_ai_system_prompt_template.json"


def _seed_rows(file_name: str) -> list[dict[str, Any]]:
    """读一份种子 JSON（数组，元素是列名到值的映射）。"""
    return json.loads((SCRIPT_DIR / file_name).read_text(encoding="utf-8"))


async def test_dec_answer_scene_becomes_available_after_reload() -> None:
    """重载前场景未登记；补齐场景行并重载后，``scene("dec-answer")`` 可取用并渲染中文。"""
    template_seed = [row for row in _seed_rows(TEMPLATE_SEED) if row["name"] == "dec_answer"][0]
    agent_seed = [row for row in _seed_rows(AGENT_SEED) if row["agent_key"] == SCENE_DEC_ANSWER][0]
    rendered_prompt = RenderedPrompt(
        name=template_seed["name"],
        version=template_seed["version"],
        text=render_template(template_seed["template"], template_seed["variables"]),
        template=template_seed["template"],
        variables=dict(template_seed["variables"]),
    )

    rows: list[AgentConfigRow] = []
    template_calls: list[tuple[str, int]] = []

    async def rows_provider() -> list[AgentConfigRow]:
        return list(rows)

    async def profile_lookup(key: str, purpose: str) -> ModelProfile:
        assert key == "deepseek-v4-flash"
        return ModelProfile(purpose=purpose, key=key, model=key)

    async def template_loader(name: str, version: int) -> RenderedPrompt:
        template_calls.append((name, version))
        assert (name, version) == ("dec_answer", 0)
        return rendered_prompt

    def agent_factory(**kwargs: Any) -> Any:
        raise AssertionError("dec-answer 是非图场景，不应建图")

    runtime = AgentRuntime(
        rows_provider=rows_provider,
        profile_lookup=profile_lookup,
        template_loader=template_loader,
        agent_factory=agent_factory,
    )

    before = await runtime.ensure_loaded()
    assert "dec-answer" not in before.agent_keys
    with pytest.raises(SceneUnavailableError):
        await runtime.scene(SCENE_DEC_ANSWER)

    rows.append(
        AgentConfigRow(
            key=agent_seed["agent_key"],
            name=agent_seed["agent_name"],
            model_key=agent_seed["model_config_key"],
            template_name=agent_seed["prompt_template_name"],
            template_version=agent_seed["prompt_template_version"],
            tools=tuple(agent_seed["tools_json"]),
            middleware=tuple(agent_seed["middleware_json"]),
            is_default=agent_seed["is_default"],
        )
    )
    # 与 POST /api/v1/system/agent-runtime/reload 同路径：先打标过期再重建
    runtime.invalidate()
    after = await runtime.ensure_loaded()

    assert "dec-answer" in after.agent_keys
    assert after.failures == {}
    assets = await runtime.scene(SCENE_DEC_ANSWER)
    assert assets.key == SCENE_DEC_ANSWER
    assert assets.purpose == PURPOSE_DEC_ANSWER
    assert assets.graph is False
    assert assets.template.name == "dec_answer"
    assert assets.template.version == 1
    assert assets.profile.purpose == PURPOSE_DEC_ANSWER
    assert assets.model_key == "deepseek-v4-flash"
    assert template_calls == [("dec_answer", 0)]

    rendered = assets.template.render({"language": "中文"})
    assert "中文" in rendered
    assert "{{" not in rendered
    assert "纯文本" in rendered
    assert rendered == rendered_prompt.text
