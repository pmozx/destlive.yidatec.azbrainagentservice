"""dec-answer 话术场景的种子 / 补数 SQL 可重复执行与重载可用回归。

- 补数 SQL 用 SQLite 兼容方言真跑两遍：首次插入、重复执行不撞主键也不覆盖已有行；
- 装配快照从「缺 dec-answer 行」到「补行后重载」：重载前取场景报 503 场景未登记，
  重载后 ``scene("dec-answer")`` 返回模板骨架（可渲染中文）与 ``dec_answer`` 模型档案。
"""

from __future__ import annotations

import json
import sqlite3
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
DEC_PATCH_SQL = "patch_prompt_template_dec_answer.sql"


def _seed_rows(file_name: str) -> list[dict[str, Any]]:
    """读一份种子 JSON（数组，元素是列名到值的映射）。"""
    return json.loads((SCRIPT_DIR / file_name).read_text(encoding="utf-8"))


def _sqlite_compatible(sql: str) -> str:
    """把 MySQL 方言的两个写法替换成 SQLite 等价物（只用于单测执行验证）。"""
    return sql.replace("::jsonb", "").replace("now()", "CURRENT_TIMESTAMP")


def _create_tables(conn: sqlite3.Connection) -> None:
    """按运维脚本用到的列建最小表结构。"""
    conn.executescript(
        """
        CREATE TABLE sbp_ai_system_prompt_template (
            uuid TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            module TEXT,
            version INTEGER,
            template TEXT,
            variables TEXT,
            remark TEXT,
            status TEXT,
            created_time TEXT,
            updated_time TEXT,
            UNIQUE (name, version)
        );
        CREATE TABLE sbp_ai_system_agent_config (
            uuid TEXT PRIMARY KEY,
            agent_key TEXT NOT NULL UNIQUE,
            agent_name TEXT,
            model_config_key TEXT,
            prompt_template_name TEXT,
            prompt_template_version INTEGER,
            tools_json TEXT,
            middleware_json TEXT,
            description TEXT,
            enabled INTEGER,
            is_default INTEGER,
            sort INTEGER,
            created_time TEXT,
            updated_time TEXT
        );
        """
    )


def test_dec_answer_patch_sql_is_repeatable_and_matches_seeds() -> None:
    """补数 SQL 连续执行两遍只落一行，值与种子一致；重复执行不报错。"""
    sql = _sqlite_compatible((SCRIPT_DIR / DEC_PATCH_SQL).read_text(encoding="utf-8"))
    template_seed = [row for row in _seed_rows(TEMPLATE_SEED) if row["name"] == "dec_answer"][0]
    agent_seed = [row for row in _seed_rows(AGENT_SEED) if row["agent_key"] == SCENE_DEC_ANSWER][0]

    conn = sqlite3.connect(":memory:")
    try:
        _create_tables(conn)
        conn.executescript(sql)
        conn.executescript(sql)

        templates = conn.execute(
            "SELECT uuid, module, status, template, variables FROM sbp_ai_system_prompt_template"
        ).fetchall()
        agents = conn.execute(
            "SELECT uuid, agent_name, model_config_key, prompt_template_name, prompt_template_version, "
            "tools_json, middleware_json, enabled, is_default, sort FROM sbp_ai_system_agent_config"
        ).fetchall()
    finally:
        conn.close()

    assert len(templates) == 1
    tmpl_uuid, module, status, template_text, variables_json = templates[0]
    assert tmpl_uuid == "8f1a4c2d7b3e4f50a9c6d81b2e3f4a78"
    assert (module, status) == ("kb", "active")
    assert template_text == template_seed["template"]
    assert json.loads(variables_json) == template_seed["variables"] == {"language": "中文"}

    assert len(agents) == 1
    (
        agent_uuid,
        agent_name,
        model_key,
        template_name,
        template_version,
        tools_json,
        middleware_json,
        enabled,
        is_default,
        sort,
    ) = agents[0]
    assert agent_uuid == "9e2b5d3c8a4f5b61b0d7e92c3f4a5b89"
    assert (agent_name, model_key, template_name, template_version) == (
        "旅程话术",
        "deepseek-v4-flash",
        "dec_answer",
        0,
    )
    assert json.loads(tools_json) == [] and json.loads(middleware_json) == []
    assert (enabled, is_default, sort) == (1, 0, 60)
    assert agent_seed["enabled"] is True and agent_seed["is_default"] is False
    assert agent_seed["sort"] == 60


def test_dec_answer_patch_sql_keeps_existing_manual_rows() -> None:
    """重复执行不覆盖已有同名模板与同键场景行（不 UPDATE 人工改动）。"""
    sql = _sqlite_compatible((SCRIPT_DIR / DEC_PATCH_SQL).read_text(encoding="utf-8"))
    conn = sqlite3.connect(":memory:")
    try:
        _create_tables(conn)
        conn.execute(
            "INSERT INTO sbp_ai_system_prompt_template "
            "(uuid, name, module, version, template, variables, remark, status) "
            "VALUES (?, 'dec_answer', 'kb', 1, '人工骨架', '{\"language\":\"中文\"}', '人工定制', 'active')",
            ("00000000-0000-0000-0000-000000000001",),
        )
        conn.execute(
            "INSERT INTO sbp_ai_system_agent_config "
            "(uuid, agent_key, agent_name, model_config_key, prompt_template_name, "
            "prompt_template_version, tools_json, middleware_json, description, enabled, is_default, sort) "
            "VALUES (?, 'dec-answer', '人工名称', 'deepseek-v4-flash', 'dec_answer', 0, '[]', '[]', "
            "'人工说明', 1, 0, 99)",
            ("00000000-0000-0000-0000-000000000002",),
        )
        conn.executescript(sql)
        conn.executescript(sql)

        template_count = conn.execute(
            "SELECT COUNT(*) FROM sbp_ai_system_prompt_template WHERE name = 'dec_answer'"
        ).fetchone()[0]
        agent_row = conn.execute(
            "SELECT agent_name, description, sort FROM sbp_ai_system_agent_config WHERE agent_key = 'dec-answer'"
        ).fetchone()
        template_row = conn.execute(
            "SELECT uuid, template, remark FROM sbp_ai_system_prompt_template WHERE name = 'dec_answer'"
        ).fetchone()
    finally:
        conn.close()

    assert template_count == 1
    assert template_row == ("00000000-0000-0000-0000-000000000001", "人工骨架", "人工定制")
    assert agent_row == ("人工名称", "人工说明", 99)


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
