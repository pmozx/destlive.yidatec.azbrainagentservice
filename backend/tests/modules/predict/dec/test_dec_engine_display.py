"""预测 03 判定引擎展示口径单测：卡片排序、暂停、动作、命中规则与确定性文案。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

from app.modules.predict.dec import engine as engine_module
from app.modules.predict.dec.engine import evaluate
from app.modules.predict.dec.schema import DecConfigSnapshot, DecFacts
from tests.modules.predict.dec_support import (
    COMPLETE_TASK_ACTION,
    CONFIRM_RECEIPT_ACTION,
    RecordingLogger,
    _cond,
    _group,
    _node,
    _rule,
    config_data,
    facts,
    facts_data,
    snapshot,
)


def _decision(snapshot_obj: DecConfigSnapshot, facts_obj: DecFacts, **kwargs: Any) -> dict[str, Any]:
    """执行一次判定并把结果转成可比较的普通字典。"""
    return asdict(evaluate(snapshot_obj, facts_obj, **kwargs))


def _node_ids(decision: dict[str, Any]) -> list[str]:
    """按输出顺序取出卡片节点 ID。"""
    return [item["node_id"] for item in decision["cards"]]


def _install_logger(monkeypatch: pytest.MonkeyPatch) -> RecordingLogger:
    """把引擎模块日志替换为采集桩。"""
    logs = RecordingLogger()
    monkeypatch.setattr(engine_module, "logger", logs)
    return logs


def _config(
    nodes: list[dict[str, Any]],
    rules: list[dict[str, Any]] | None = None,
    *,
    journeys: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构造默认单阶段测试快照数据（j1 / s1）。"""
    default_journeys = [
        {
            "id": "j1",
            "name": "测试旅程",
            "stages": [{"id": "s1", "name": "测试阶段", "order": 1}],
        }
    ]
    return config_data(
        journeys=default_journeys if journeys is None else journeys,
        nodes=nodes,
        rules=rules or [],
    )


def _task_row(
    node_id: str,
    *,
    completed: bool = False,
    task_ref: str | None = None,
    instance_id: str = "ji1",
) -> dict[str, Any]:
    """构造一条 04 任务事实。"""
    return {
        "task_ref": task_ref or f"t-{instance_id}-{node_id}",
        "journey_instance_id": instance_id,
        "node_id": node_id,
        "completed": completed,
    }


def _facts_for(
    rows: list[dict[str, Any]],
    *,
    journeys: list[dict[str, Any]] | None = None,
    devices: list[dict[str, Any]] | None = None,
    employee: dict[str, Any] | None = None,
) -> DecFacts:
    """用自定义任务行与实例列表构造 04 事实快照。"""
    return facts(
        facts_data(
            journeys=(
                [{"instance_id": "ji1", "template_id": "j1"}]
                if journeys is None
                else journeys
            ),
            tasks=rows,
            devices=[] if devices is None else devices,
            employee=employee,
        )
    )


def test_cards_sorted_by_instance_stage_and_node_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """卡片按实例顺序 → 阶段 (order, 数组下标) → 节点 (order, 下标) 排序。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "测试旅程",
            "stages": [
                {"id": "late", "name": "晚期", "order": 2},
                {"id": "early", "name": "早期", "order": 1},
            ],
        }
    ]
    nodes = [
        _node("late_a", journey_id="j1", stage_id="late", title="晚期节点", order=1),
        _node("early_b", journey_id="j1", stage_id="early", title="早期 B", order=2),
        _node("early_a", journey_id="j1", stage_id="early", title="早期 A", order=1),
        _node("early_none", journey_id="j1", stage_id="early", title="早期无序号", order=None),
    ]
    snap = snapshot(_config(nodes, journeys=journeys))
    rows = [
        _task_row(node_id, task_ref=f"t-{instance}-{node_id}", instance_id=instance)
        for instance in ("ji1", "ji2")
        for node_id in ("late_a", "early_b", "early_a", "early_none")
    ]
    facts_obj = _facts_for(
        rows,
        journeys=[
            {"instance_id": "ji1", "template_id": "j1"},
            {"instance_id": "ji2", "template_id": "j1"},
        ],
    )
    decision = _decision(snap, facts_obj)
    expected_nodes = ["early_a", "early_b", "early_none", "late_a"]
    assert [(card["journey_instance_id"], card["node_id"]) for card in decision["cards"]] == [
        ("ji1", node_id) for node_id in expected_nodes
    ] + [("ji2", node_id) for node_id in expected_nodes]
    assert [state["journey_instance_id"] for state in decision["journeys"]] == ["ji1", "ji2"]
    assert all(state["reason"] == "早期必需任务尚未完成。" for state in decision["journeys"])
    assert logs.records == []


def test_pause_rule_hides_auto_nodes_and_blocks_dependent_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自动/混合节点命中 COMPLETE_TASK 且未完成时暂停出卡；依赖节点不提前解锁，他旅程正常。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "旅程一",
            "stages": [{"id": "s1", "name": "测试阶段", "order": 1}],
        },
        {
            "id": "j2",
            "name": "旅程二",
            "stages": [{"id": "s2", "name": "另一阶段", "order": 1}],
        },
    ]
    nodes = [
        _node(
            "ext_auto",
            journey_id="j1",
            stage_id="s1",
            title="外部自动",
            completion="EXTERNAL_EVENT",
            order=1,
        ),
        _node(
            "hyb_both",
            journey_id="j1",
            stage_id="s1",
            title="混合双命中",
            completion="HYBRID",
            order=2,
        ),
        _node(
            "child",
            journey_id="j1",
            stage_id="s1",
            title="依赖子节点",
            parent_ids=["hyb_both"],
            order=3,
        ),
        _node(
            "confirm_auto",
            journey_id="j1",
            stage_id="s1",
            title="员工确认命自动",
            order=4,
        ),
        _node(
            "ext_plain",
            journey_id="j1",
            stage_id="s1",
            title="外部无规则",
            completion="EXTERNAL_EVENT",
            order=5,
        ),
        _node(
            "hyb_plain",
            journey_id="j1",
            stage_id="s1",
            title="混合无规则",
            completion="HYBRID",
            order=6,
        ),
        _node("other", journey_id="j2", stage_id="s2", title="其他旅程节点", order=1),
    ]
    rules = [
        _rule(
            "r_ext_complete",
            "COMPLETE_TASK",
            ["ext_auto"],
            [_group([_cond("region", "eq", "上海")])],
        ),
        _rule(
            "r_hyb_complete",
            "COMPLETE_TASK",
            ["hyb_both"],
            [_group([_cond("region", "eq", "上海")])],
        ),
        _rule(
            "r_hyb_allow",
            "ALLOW_MANUAL",
            ["hyb_both"],
            [_group([_cond("region", "eq", "上海")])],
        ),
        _rule(
            "r_child_unlock",
            "UNLOCK_TASK",
            ["child"],
            [_group([_cond("region", "eq", "上海")])],
        ),
        _rule(
            "r_confirm_complete",
            "COMPLETE_TASK",
            ["confirm_auto"],
            [_group([_cond("region", "eq", "上海")])],
        ),
    ]
    snap = snapshot(_config(nodes, rules, journeys=journeys))
    rows = [
        _task_row(node_id)
        for node_id in ("ext_auto", "hyb_both", "child", "confirm_auto", "ext_plain", "hyb_plain")
    ] + [_task_row("other", task_ref="t-ji2-other", instance_id="ji2")]
    facts_obj = _facts_for(
        rows,
        journeys=[
            {"instance_id": "ji1", "template_id": "j1"},
            {"instance_id": "ji2", "template_id": "j2"},
        ],
    )
    decision = _decision(snap, facts_obj)
    assert [(card["journey_instance_id"], card["node_id"]) for card in decision["cards"]] == [
        ("ji1", "confirm_auto"),
        ("ji1", "ext_plain"),
        ("ji1", "hyb_plain"),
        ("ji2", "other"),
    ]
    confirm_card = next(card for card in decision["cards"] if card["node_id"] == "confirm_auto")
    assert confirm_card["reason"] == "测试阶段可办理"
    assert confirm_card["matched_rule_ids"] == ["r_confirm_complete"]
    assert confirm_card["actions"] == [COMPLETE_TASK_ACTION]
    for node_id in ("ext_plain", "hyb_plain"):
        plain_card = next(card for card in decision["cards"] if card["node_id"] == node_id)
        assert plain_card["actions"] == []
        assert plain_card["reason"] == "测试阶段可办理"
    assert decision["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「外部自动」等待根据办理规则自动完成中。"
    )
    assert decision["journeys"][1]["reason"] == "另一阶段必需任务尚未完成。"
    assert decision["gaps"] == ["根据办理规则自动完成中", "前置任务尚未完成"]
    assert logs.records == []


def test_matched_rule_ids_dedup_and_keep_snapshot_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """命中规则包含真规则的所有动作，按快照顺序去重保序；命中断言动作标签固定。"""
    logs = _install_logger(monkeypatch)
    nodes = [_node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1)]
    rules = [
        _rule("dup", "UNLOCK_TASK", ["n1"], [_group([_cond("region", "eq", "上海")])]),
        _rule("r_allow", "ALLOW_MANUAL", ["n1"], [_group([_cond("region", "eq", "上海")])]),
        _rule("dup", "UNLOCK_TASK", ["n1"], [_group([_cond("position", "eq", "Sales")])]),
        _rule("r_false", "UNLOCK_TASK", ["n1"], [_group([_cond("region", "eq", "北京")])]),
        _rule("r_assign", "ASSIGN_TASK", ["n1"], [_group([_cond("accountStatus", "eq", "有效")])]),
    ]
    snap = snapshot(_config(nodes, rules))
    decision = _decision(snap, _facts_for([_task_row("n1")]))
    assert _node_ids(decision) == ["n1"]
    stored = decision["cards"][0]
    assert stored["matched_rule_ids"] == ["dup", "r_allow", "r_assign"]
    assert stored["reason"] == "已满足办理条件"
    assert stored["actions"] == [COMPLETE_TASK_ACTION]
    assert logs.records == []


def test_same_action_rules_are_ored_and_only_true_ids_matched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同节点同动作多条规则取或：任一为真即可推荐，未命中规则不进 matched_rule_ids。"""
    logs = _install_logger(monkeypatch)
    nodes = [_node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1)]
    rules = [
        _rule("r_false", "UNLOCK_TASK", ["n1"], [_group([_cond("position", "eq", "Engineer")])]),
        _rule("r_true", "UNLOCK_TASK", ["n1"], [_group([_cond("region", "eq", "上海")])]),
    ]
    snap = snapshot(_config(nodes, rules))
    hit = _decision(snap, _facts_for([_task_row("n1")]))
    assert _node_ids(hit) == ["n1"]
    assert hit["cards"][0]["matched_rule_ids"] == ["r_true"]
    miss = _decision(snap, _facts_for([_task_row("n1")], employee={"region": "北京"}))
    assert _node_ids(miss) == []
    assert logs.records == []


def test_card_reason_templates_and_action_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """卡片原因逐字模板：空旅程可办理 / 前置已完成 / 命中规则；动作标签两固定值。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="节点 A", order=1),
        _node("b", journey_id="j1", stage_id="s1", title="节点 B", parent_ids=["a"], order=2),
        _node("c", journey_id="j1", stage_id="s1", title="节点 C", order=3),
        _node(
            "d",
            journey_id="j1",
            stage_id="s1",
            title="节点 D",
            completion="HYBRID",
            order=4,
        ),
    ]
    rules = [
        _rule("r_manual", "ALLOW_MANUAL", ["d"], [_group([_cond("region", "eq", "上海")])]),
    ]
    snap = snapshot(_config(nodes, rules))
    facts_obj = _facts_for(
        [
            _task_row("a", completed=True),
            _task_row("b"),
            _task_row("c"),
            _task_row("d"),
        ]
    )
    decision = _decision(snap, facts_obj)
    reasons = {card["node_id"]: card for card in decision["cards"]}
    assert reasons["b"]["reason"] == "前置任务「节点 A」已完成"
    assert reasons["b"]["actions"] == [COMPLETE_TASK_ACTION]
    assert reasons["c"]["reason"] == "测试阶段可办理"
    assert reasons["c"]["actions"] == [COMPLETE_TASK_ACTION]
    assert reasons["d"]["reason"] == "已满足办理条件"
    assert reasons["d"]["actions"] == [CONFIRM_RECEIPT_ACTION]
    assert logs.records == []


def test_waiting_reason_prerequisite_and_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    """前置未完成：旅程原因追加等待尾句并写入 gaps。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="前置节点", order=1),
        _node(
            "b",
            journey_id="j1",
            stage_id="s1",
            title="后续节点",
            parent_ids=["a"],
            order=2,
        ),
    ]
    snap = snapshot(_config(nodes))
    decision = _decision(snap, _facts_for([_task_row("a"), _task_row("b")]))
    assert decision["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「后续节点」等待前置任务尚未完成。"
    )
    assert decision["gaps"] == ["前置任务尚未完成"]
    assert logs.records == []


def test_waiting_reason_device_missing_keeps_card_and_reports_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """设备缺失：签收卡仍展示但无动作，旅程原因与 gaps 报设备等待原因。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node(
            "receipt",
            journey_id="j1",
            stage_id="s1",
            title="iPad 签收",
            completion="HYBRID",
            order=1,
        )
    ]
    rules = [
        _rule(
            "ipad",
            "ALLOW_MANUAL",
            ["receipt"],
            [_group([_cond("deviceType", "eq", "iPad"), _cond("deviceStatus", "eq", "已发放")])],
        )
    ]
    snap = snapshot(_config(nodes, rules))
    missing = _decision(snap, _facts_for([_task_row("receipt")], devices=[]))
    assert _node_ids(missing) == ["receipt"]
    assert missing["cards"][0]["actions"] == []
    assert missing["cards"][0]["matched_rule_ids"] == []
    assert missing["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「iPad 签收」等待设备尚未发放或签收。"
    )
    assert missing["gaps"] == ["设备尚未发放或签收"]
    present = _decision(
        snap,
        _facts_for(
            [_task_row("receipt")],
            devices=[
                {
                    "device_ref": "d-ipad",
                    "type": "iPad",
                    "status": "已发放",
                    "issued_on": "2026-12-10",
                    "received_on": "",
                }
            ],
        ),
    )
    assert present["journeys"][0]["reason"] == "测试阶段必需任务尚未完成。"
    assert present["gaps"] == []
    assert present["cards"][0]["matched_rule_ids"] == ["ipad"]
    assert present["cards"][0]["actions"] == [CONFIRM_RECEIPT_ACTION]
    assert logs.records == []


def test_waiting_reason_condition_not_met(monkeypatch: pytest.MonkeyPatch) -> None:
    """解锁条件未满足：节点不出卡，旅程原因与 gaps 报办理条件尚未满足。"""
    logs = _install_logger(monkeypatch)
    nodes = [_node("n1", journey_id="j1", stage_id="s1", title="条件节点", order=1)]
    rules = [
        _rule("r", "UNLOCK_TASK", ["n1"], [_group([_cond("region", "eq", "北京")])])
    ]
    snap = snapshot(_config(nodes, rules))
    decision = _decision(snap, _facts_for([_task_row("n1")]))
    assert decision["cards"] == []
    assert decision["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「条件节点」等待办理条件尚未满足。"
    )
    assert decision["gaps"] == ["办理条件尚未满足"]
    assert logs.records == []


def test_waiting_reason_auto_complete_in_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    """自动/混合节点命中 COMPLETE_TASK 未回写：不出卡，报根据办理规则自动完成中。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node(
            "auto",
            journey_id="j1",
            stage_id="s1",
            title="自动完成节点",
            completion="EXTERNAL_EVENT",
            order=1,
        )
    ]
    rules = [
        _rule(
            "r_complete",
            "COMPLETE_TASK",
            ["auto"],
            [_group([_cond("accountStatus", "eq", "有效")])],
        )
    ]
    snap = snapshot(_config(nodes, rules))
    decision = _decision(snap, _facts_for([_task_row("auto")]))
    assert decision["cards"] == []
    assert decision["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「自动完成节点」等待根据办理规则自动完成中。"
    )
    assert decision["gaps"] == ["根据办理规则自动完成中"]
    assert logs.records == []


def test_gaps_dedup_and_keep_first_waiting_node_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """多个等待节点：gaps 按节点顺序去重，旅程尾句取首个等待节点。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="未解锁一", order=1),
        _node("b", journey_id="j1", stage_id="s1", title="未解锁二", order=2),
        _node("c", journey_id="j1", stage_id="s1", title="子节点", parent_ids=["a"], order=3),
    ]
    rules = [
        _rule("r_a", "UNLOCK_TASK", ["a"], [_group([_cond("region", "eq", "北京")])]),
        _rule("r_b", "UNLOCK_TASK", ["b"], [_group([_cond("region", "eq", "广州")])]),
    ]
    snap = snapshot(_config(nodes, rules))
    facts_obj = _facts_for([_task_row("a"), _task_row("b"), _task_row("c")])
    decision = _decision(snap, facts_obj)
    assert decision["journeys"][0]["reason"] == (
        "测试阶段必需任务尚未完成。其中「未解锁一」等待办理条件尚未满足。"
    )
    assert decision["gaps"] == ["办理条件尚未满足", "前置任务尚未完成"]
    assert logs.records == []


def test_parallel_journeys_keep_independent_states(monkeypatch: pytest.MonkeyPatch) -> None:
    """并行旅程各自计算计分、阶段与卡片，互不串扰。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "旅程一",
            "stages": [{"id": "s1", "name": "首日", "order": 1}],
        },
        {
            "id": "j2",
            "name": "旅程二",
            "stages": [{"id": "s2", "name": "其他", "order": 1}],
        },
    ]
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="旅程一节点", order=1),
        _node("b", journey_id="j2", stage_id="s2", title="旅程二节点", order=1),
    ]
    snap = snapshot(_config(nodes, journeys=journeys))
    facts_obj = _facts_for(
        [
            _task_row("a", instance_id="ji1"),
            _task_row("b", completed=True, instance_id="ji2"),
        ],
        journeys=[
            {"instance_id": "ji1", "template_id": "j1"},
            {"instance_id": "ji2", "template_id": "j2"},
        ],
    )
    decision = _decision(snap, facts_obj)
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["s1"],
            "completed": False,
            "reason": "首日必需任务尚未完成。",
        },
        {
            "journey_instance_id": "ji2",
            "current_stage_ids": [],
            "completed": True,
            "reason": "所有必需任务均已完成。",
        },
    ]
    assert [(card["journey_instance_id"], card["node_id"]) for card in decision["cards"]] == [
        ("ji1", "a")
    ]
    assert decision["gaps"] == []
    assert logs.records == []


def test_baseline_stage_advance_after_first_day_required_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验收基线 3：首日必需任务全部完成后进入第一周，进度按跨阶段 2/3 向下取整。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "入职旅程",
            "stages": [
                {"id": "d1", "name": "入职首日", "order": 1},
                {"id": "w1", "name": "第一周", "order": 2},
            ],
        }
    ]
    nodes = [
        _node("a", journey_id="j1", stage_id="d1", title="首日任务 A", order=1),
        _node("b", journey_id="j1", stage_id="d1", title="首日任务 B", order=2),
        _node("c", journey_id="j1", stage_id="w1", title="第一周任务", order=3),
    ]
    rule = _rule(
        "w1_gate",
        "UNLOCK_TASK",
        ["c"],
        [
            _group(
                [
                    _cond("progress", "eq", 66, ref="j1"),
                    _cond("stage", "eq", "current", ref="w1", join="AND"),
                ]
            )
        ],
    )
    snap = snapshot(_config(nodes, [rule], journeys=journeys))
    facts_obj = _facts_for(
        [
            _task_row("a", completed=True),
            _task_row("b", completed=True),
            _task_row("c"),
        ]
    )
    decision = _decision(snap, facts_obj)
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["w1"],
            "completed": False,
            "reason": "第一周必需任务尚未完成。",
        }
    ]
    assert _node_ids(decision) == ["c"]
    assert decision["gaps"] == []
    assert logs.records == []
