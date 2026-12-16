"""场景登记表与三份种子 + 运维 SQL 的一致性（``app.core.agents.scenes``）。

场景是代码接缝：``SCENES`` 说「哪个键属于哪个用途、要不要成图」，种子 JSON 说「这个键
配哪个模板、哪个模型」。两边对不上时的表现是运行期才炸（FAQ 任务失败、建议元数据降级、
二判静默 fail-open），所以用纯文件级用例把它们钉在一起：

1. 每个场景在 ``sbp_ai_system_agent_config.json`` 里恰好一行且启用；
2. 该行引用的模板在 ``sbp_ai_system_prompt_template.json`` 里存在且 ``active``；
3. 该行引用的模型键在 ``sbp_ai_system_model_config.json`` 里存在且启用；
4. ``graph`` 与场景类型一致：只有问答装配成图，其余场景用 ``AgentRuntime.scene`` 取用；
5. 存量库脚本 ``patch_prompt_template_scenes.sql`` 覆盖同一批键与模板——新库靠种子、
   存量库靠它，漏一条就是「新库好用、存量库失败」。

不连数据库：只读文件。
"""

import json
from typing import Any

from app.config.path_conf import SCRIPT_DIR
from app.core.agents import (
    PURPOSES,
    SCENE_GRADE_JUDGE,
    SCENE_KB_ANSWER,
    SCENE_PARSE_FAQ,
    SCENE_PARSE_SUGGEST,
    SCENE_QC_REPORT_SUMMARY,
    SCENE_QC_RULE_JUDGE,
    SCENES,
)

AGENT_SEED = "sbp_ai_system_agent_config.json"
TEMPLATE_SEED = "sbp_ai_system_prompt_template.json"
MODEL_SEED = "sbp_ai_system_model_config.json"
PATCH_SQL = "patch_prompt_template_scenes.sql"

#: 只有问答走图；其余场景不建图，也不占 checkpointer
GRAPH_SCENES = {SCENE_KB_ANSWER}
NON_GRAPH_SCENES = {
    SCENE_PARSE_FAQ,
    SCENE_PARSE_SUGGEST,
    SCENE_GRADE_JUDGE,
    SCENE_QC_RULE_JUDGE,
    SCENE_QC_REPORT_SUMMARY,
}


def _rows(file_name: str) -> list[dict[str, Any]]:
    """读一份种子 JSON（与启动种子同口径：数组，元素是列名到值的映射）。"""
    return json.loads((SCRIPT_DIR / file_name).read_text(encoding="utf-8"))


def test_scene_table_covers_the_known_scenes() -> None:
    """登记表就这几个键，每个映射到一个已知用途，且只有问答装配成图。"""
    assert set(SCENES) == {
        SCENE_KB_ANSWER,
        SCENE_PARSE_FAQ,
        SCENE_PARSE_SUGGEST,
        SCENE_GRADE_JUDGE,
        SCENE_QC_RULE_JUDGE,
        SCENE_QC_REPORT_SUMMARY,
    }
    for key, spec in SCENES.items():
        assert spec.key == key
        assert spec.purpose in PURPOSES, f"{key} 的用途 {spec.purpose} 没有超时与槽位定义"
        assert spec.label, f"{key} 缺展示名（装配日志与失败文案要用）"
        assert spec.graph is (key in GRAPH_SCENES), f"{key} 的 graph 与场景类型不一致"


def test_every_scene_has_one_enabled_config_row() -> None:
    """每个场景在智能体配置种子里恰好一行且启用，用途不重不漏。"""
    rows = {row["agent_key"]: row for row in _rows(AGENT_SEED)}

    assert set(SCENES) <= set(rows), "场景缺配置行：新库启动后该场景不可用"

    for key in SCENES:
        row = rows[key]
        assert row["enabled"] is True, f"{key} 的种子行必须启用"
        assert row["prompt_template_name"], f"{key} 必须指向一条模板"
        assert row["model_config_key"], f"{key} 必须指向一个模型键"

    defaults = [row["agent_key"] for row in rows.values() if row["is_default"]]
    assert defaults == [SCENE_KB_ANSWER], "默认键仍只给问答：解析场景靠 scene() 取用，不是默认智能体"


def test_scene_templates_are_published_in_seed() -> None:
    """场景引用的模板在模板种子里存在且有 ``active`` 版本（装配取 active 中最大版本）。

    同名模板允许带多版本（FAQ 模板 v2 起），所以这里按 name 分组，只要求发布版存在，
    不再要求「恰好一条 v1」——否则升版就得改这条断言，等于把版本号钉死在测试里。
    """
    templates: dict[str, list[dict[str, Any]]] = {}
    for row in _rows(TEMPLATE_SEED):
        templates.setdefault(row["name"], []).append(row)
    agent_rows = {row["agent_key"]: row for row in _rows(AGENT_SEED)}

    for key in SCENES:
        name = agent_rows[key]["prompt_template_name"]
        assert name in templates, f"{key} 引用的模板 {name} 不在模板种子里"
        versions = templates[name]
        assert all(row["module"] == "kb" for row in versions)
        published = [row for row in versions if row["status"] == "active"]
        assert published, f"{name} 没有 active 版本：新库装配期取不到骨架"
        assert max(row["version"] for row in published) >= 1


def test_scene_model_keys_exist_and_are_chat_models() -> None:
    """场景行引用的模型键在模型种子里存在、启用，且是 chat 类型（不是 embedding / rerank）。"""
    models = {row["model_config_key"]: row for row in _rows(MODEL_SEED)}

    for row in _rows(AGENT_SEED):
        if row["agent_key"] not in SCENES:
            continue
        model_key = row["model_config_key"]
        assert model_key in models, f"{row['agent_key']} 引用的模型键 {model_key} 不存在"
        assert models[model_key]["enabled"] is True
        assert models[model_key]["model_type"] == "chat", f"{model_key} 不是对话模型"


def test_ops_patch_sql_covers_the_same_rows() -> None:
    """存量库脚本能补齐同一批场景行与模板（幂等 SQL 是存量库唯一的补数路径）。"""
    sql = (SCRIPT_DIR / PATCH_SQL).read_text(encoding="utf-8")
    agent_rows = {row["agent_key"]: row for row in _rows(AGENT_SEED)}

    for key in NON_GRAPH_SCENES:
        assert f"'{key}'" in sql, f"{PATCH_SQL} 缺 {key} 的登记行"
        name = agent_rows[key]["prompt_template_name"]
        assert f"'{name}'" in sql, f"{PATCH_SQL} 缺模板 {name}"
    assert "WHERE NOT EXISTS" in sql, "脚本必须幂等：重复执行不能撞主键或覆盖人工改动"
