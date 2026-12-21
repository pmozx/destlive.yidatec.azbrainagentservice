"""预测 03 判定引擎契约边界单测：全字段/运算符/来源、折叠、非法处理、对不上与计分。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

from app.modules.predict.dec import engine as engine_module
from app.modules.predict.dec.engine import evaluate
from app.modules.predict.dec.schema import DecConfigSnapshot, DecFacts
from tests.modules.predict.dec_support import (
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

#: 字段/运算符样例共用的设备事实（as_of 2026-12-13，发放 2026-12-10 即 sentDays=3）
_FIELD_DEVICE = {
    "device_ref": "d-field",
    "type": "iPad",
    "status": "已发放",
    "issued_on": "2026-12-10",
    "received_on": "2026-12-11",
}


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


def _single_stage_journey() -> list[dict[str, Any]]:
    """单阶段测试旅程模板（j1 / s1）。"""
    return [
        {
            "id": "j1",
            "name": "测试旅程",
            "stages": [{"id": "s1", "name": "测试阶段", "order": 1}],
        }
    ]


def _config(
    nodes: list[dict[str, Any]],
    rules: list[dict[str, Any]] | None = None,
    *,
    journeys: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构造单阶段测试快照数据。"""
    return config_data(
        journeys=_single_stage_journey() if journeys is None else journeys,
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
    template_id: str = "j1",
    instance_id: str = "ji1",
    devices: list[dict[str, Any]] | None = None,
    employee: dict[str, Any] | None = None,
    as_of: str = "2026-12-13T09:00:00+08:00",
) -> DecFacts:
    """用自定义任务行构造 04 事实快照。"""
    return facts(
        facts_data(
            as_of=as_of,
            employee=employee,
            devices=[] if devices is None else devices,
            journeys=[{"instance_id": instance_id, "template_id": template_id}],
            tasks=rows,
        )
    )


def _field_nodes() -> list[dict[str, Any]]:
    """字段矩阵用的三个节点：目标、待办与带截止日期的引用节点。"""
    return [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n2", journey_id="j1", stage_id="s1", title="待办节点", order=2),
        _node("due_ref", journey_id="j1", stage_id="s1", title="截止节点", order=3, due="2026-12-20"),
    ]


def _field_snapshot(condition: dict[str, Any]) -> DecConfigSnapshot:
    """构造一条解锁目标节点的单条件规则快照。"""
    rule = _rule("r", "UNLOCK_TASK", ["n1"], [_group([condition])])
    return snapshot(_config(_field_nodes(), [rule]))


def _field_facts(
    *,
    devices: list[dict[str, Any]] | None = None,
    employee: dict[str, Any] | None = None,
) -> DecFacts:
    """字段矩阵默认事实：目标与待办均未完成，设备样例满足发放满 3 天。"""
    rows = [_task_row("n1"), _task_row("n2")]
    default_devices = [_FIELD_DEVICE] if devices is None else devices
    return _facts_for(rows, devices=default_devices, employee=employee)


@pytest.mark.parametrize(
    ("field", "op", "value", "kwargs"),
    [
        ("department", "eq", "sales", {}),
        ("department", "in", "sales", {}),
        ("department", "out", "west", {}),
        ("department", "ne", "west", {}),
        ("position", "eq", "Sales", {}),
        ("position", "ne", "Other", {}),
        ("region", "eq", "上海", {}),
        ("region", "ne", "北京", {}),
        ("status", "eq", "在职", {}),
        ("status", "eq", "ACTIVE", {"source": "employee"}),
        ("accountStatus", "eq", "有效", {}),
        ("accountStatus", "eq", "ACTIVE", {"source": "employee"}),
        ("onboardDate", "eq", "2026-12-13", {"source": "time"}),
        ("onboardDate", "le", "today", {}),
        ("onboardDate", "gt", "2026-12-12", {}),
        ("days", "eq", 1, {}),
        ("days", "ne", 2, {}),
        ("days", "gt", 0, {}),
        ("days", "ge", 1, {}),
        ("days", "lt", 2, {}),
        ("days", "le", 1, {}),
        ("today", "eq", "2026-12-13", {}),
        ("today", "gt", "2026-12-12", {}),
        ("today", "ge", "2026-12-13", {}),
        ("today", "lt", "2026-12-14", {}),
        ("today", "le", "2026-12-13", {}),
        ("due", "ge", "today", {"ref": "due_ref"}),
        ("due", "lt", "2026-12-21", {"ref": "due_ref"}),
        ("journey", "eq", "active", {"ref": "j1", "source": "journey"}),
        ("progress", "eq", 0, {"ref": "j1", "source": "journey"}),
        ("progress", "ge", 0, {"ref": "j1"}),
        ("progress", "lt", 100, {"ref": "j1"}),
        ("stage", "eq", "current", {"ref": "s1", "source": "stage"}),
        ("task", "eq", "pending", {"ref": "n2", "source": "task"}),
        ("deviceType", "eq", "iPad", {"source": "device"}),
        ("deviceStatus", "eq", "已发放", {}),
        ("sent", "eq", "2026-12-10", {}),
        ("sent", "le", "today", {}),
        ("received", "eq", "2026-12-11", {}),
        ("received", "le", "today", {}),
        ("sentDays", "ge", 3, {}),
        ("sentDays", "lt", 4, {}),
    ],
)
def test_all_fields_operators_and_sources_hit_rule(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    op: str,
    value: Any,
    kwargs: dict[str, Any],
) -> None:
    """18 字段、8 运算符与 6 类来源（可省略/显式）在满足条件时命中并给出目标卡。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(_field_snapshot(_cond(field, op, value, **kwargs)), _field_facts())
    assert "n1" in _node_ids(decision)
    assert logs.records == []


@pytest.mark.parametrize(
    ("field", "op", "value", "kwargs"),
    [
        ("department", "in", "hr", {}),
        ("department", "out", "sales", {}),
        ("department", "eq", "hr", {}),
        ("position", "eq", "Engineer", {}),
        ("region", "ne", "上海", {}),
        ("days", "eq", 2, {}),
        ("days", "gt", 1, {}),
        ("days", "ge", 2, {}),
        ("days", "lt", 1, {}),
        ("days", "le", 0, {}),
        ("due", "lt", "today", {"ref": "due_ref"}),
        ("journey", "eq", "completed", {"ref": "j1"}),
        ("progress", "ge", 1, {"ref": "j1"}),
        ("stage", "eq", "upcoming", {"ref": "s1"}),
        ("task", "eq", "completed", {"ref": "n2"}),
        ("sentDays", "ge", 4, {}),
    ],
)
def test_operator_boundaries_false_keep_target_hidden(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    op: str,
    value: Any,
    kwargs: dict[str, Any],
) -> None:
    """比较边界不满足时规则为假，目标节点不出卡且无告警。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(_field_snapshot(_cond(field, op, value, **kwargs)), _field_facts())
    assert "n1" not in _node_ids(decision)
    assert logs.records == []


@pytest.mark.parametrize(
    ("condition", "devices", "expect_card"),
    [
        (_cond("deviceType", "ne", "iPad"), [], False),
        (
            _cond("deviceType", "ne", "iPad"),
            [{"device_ref": "d-pc", "type": "电脑", "status": "已发放", "issued_on": "2026-12-10", "received_on": ""}],
            True,
        ),
        (_cond("received", "le", "today"), [], False),
        (
            _cond("received", "le", "today"),
            [{"device_ref": "d-empty", "type": "iPad", "status": "已发放", "issued_on": "2026-12-10", "received_on": ""}],
            False,
        ),
        (_cond("received", "le", "today"), [_FIELD_DEVICE], True),
    ],
    ids=[
        "device-ne-no-device",
        "device-ne-pc",
        "received-le-no-device",
        "received-le-empty-string",
        "received-le-present",
    ],
)
def test_missing_device_values_always_false(
    monkeypatch: pytest.MonkeyPatch,
    condition: dict[str, Any],
    devices: list[dict[str, Any]],
    expect_card: bool,
) -> None:
    """无设备、空串 received_on 对 ``ne`` / 日期比较同样判假，恢复事实才命中。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(_field_snapshot(condition), _field_facts(devices=devices))
    assert ("n1" in _node_ids(decision)) is expect_card
    assert logs.records == []


@pytest.mark.parametrize(
    ("due", "expect_card"),
    [("", False), ("非日期文字", False), ("2026-12-20", True)],
    ids=["empty-due", "non-date-due", "valid-due"],
)
def test_due_field_treats_non_date_and_empty_as_missing(
    monkeypatch: pytest.MonkeyPatch,
    due: str,
    expect_card: bool,
) -> None:
    """``due`` 空串或非日期文字按缺失处理，日期比较判假。"""
    logs = _install_logger(monkeypatch)
    nodes = _field_nodes()
    for node in nodes:
        if node["id"] == "due_ref":
            node["due"] = due
    rule = _rule(
        "r",
        "UNLOCK_TASK",
        ["n1"],
        [_group([_cond("due", "ge", "today", ref="due_ref")])],
    )
    decision = _decision(snapshot(_config(nodes, [rule])), _field_facts())
    assert ("n1" in _node_ids(decision)) is expect_card
    assert logs.records == []


def test_status_fields_accept_chinese_and_active_fact_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """状态字段条件接受中英文有效值，04 员工状态为中文时也按字段各自映射。"""
    logs = _install_logger(monkeypatch)
    rule = _rule(
        "r",
        "UNLOCK_TASK",
        ["n1"],
        [
            _group(
                [
                    _cond("status", "eq", "ACTIVE"),
                    _cond("accountStatus", "eq", "有效", join="AND"),
                ]
            )
        ],
    )
    facts_obj = _field_facts(
        employee={"employment_status": "在职", "account_status": "有效"}
    )
    decision = _decision(snapshot(_config(_field_nodes(), [rule])), facts_obj)
    assert "n1" in _node_ids(decision)
    assert logs.records == []


def test_unknown_account_status_blocks_rule_target_at_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """账号状态未约定非空值：告警并停推该规则目标节点，不推断停用含义。"""
    logs = _install_logger(monkeypatch)
    rule = _rule(
        "account_rule",
        "UNLOCK_TASK",
        ["n1"],
        [_group([_cond("accountStatus", "eq", "有效")])],
    )
    facts_obj = _field_facts(employee={"account_status": "DISABLED"})
    decision = _decision(snapshot(_config(_field_nodes(), [rule])), facts_obj)
    assert "n1" not in _node_ids(decision)
    assert logs.records == [
        "预测 03 规则运行期非法，已停推目标节点：rule_id=account_rule "
        "reason=员工账号状态值未约定 target_node_ids=['n1']"
    ]


def test_today_uses_as_of_converted_to_shanghai_natural_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """UTC 晚间 as_of 按 Asia/Shanghai 换算为次日，today 与 days 同口径。"""
    logs = _install_logger(monkeypatch)
    rule = _rule(
        "r",
        "UNLOCK_TASK",
        ["n1"],
        [
            _group(
                [
                    _cond("today", "eq", "2026-12-14"),
                    _cond("days", "ge", 2, join="AND"),
                ]
            )
        ],
    )
    facts_obj = _facts_for(
        [_task_row("n1"), _task_row("n2")],
        as_of="2026-12-13T20:00:00+00:00",
    )
    decision = _decision(snapshot(_config(_field_nodes(), [rule])), facts_obj)
    assert "n1" in _node_ids(decision)
    assert logs.records == []


@pytest.mark.parametrize(
    ("rule_builder", "expected_reason"),
    [
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("foo", "eq", "x")])],
            ),
            "未知字段 field=foo",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "regex", "上海")])],
            ),
            "不支持运算符 op=regex",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "in", "上海")])],
            ),
            "不支持运算符 op=in",
        ),
        (
            lambda: _rule(
                "bad",
                "EXECUTE_TASK",
                ["n1"],
                [_group([_cond("region", "eq", "上海")])],
            ),
            "未知动作 action=EXECUTE_TASK",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "eq", "上海", source="hr")])],
            ),
            "未知来源 source=hr",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "eq", "上海", source="device")])],
            ),
            "来源与字段不匹配 field=region source=device",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "eq", "上海", join="XOR")])],
            ),
            "非法 join=XOR",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("region", "eq", "上海")], join="XOR")],
            ),
            "非法 join=XOR",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("days", "ge", "2")])],
            ),
            "字段 days 条件值类型非法",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("department", "in", 5)])],
            ),
            "字段 department 条件值类型非法",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("onboardDate", "ge", "2026/12/13")])],
            ),
            "字段 onboardDate 条件值不是合法日期",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("status", "eq", "离职")])],
            ),
            "字段 status 条件值未约定",
        ),
        (
            lambda: _rule(
                "bad",
                "UNLOCK_TASK",
                ["n1"],
                [_group([_cond("accountStatus", "eq", "禁用")])],
            ),
            "字段 accountStatus 条件值未约定",
        ),
    ],
    ids=[
        "unknown-field",
        "unknown-op",
        "department-only-op",
        "unknown-action",
        "unknown-source",
        "source-mismatch",
        "condition-join",
        "group-join",
        "number-type",
        "department-type",
        "date-format",
        "status-value",
        "account-status-value",
    ],
)
def test_invalid_rule_blocks_target_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    rule_builder: Any,
    expected_reason: str,
) -> None:
    """规则编译非法一律告警并停推目标节点，不影响独立节点的卡片。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n2", journey_id="j1", stage_id="s1", title="独立节点", order=2),
    ]
    facts_obj = _facts_for([_task_row("n1"), _task_row("n2")])
    decision = _decision(snapshot(_config(nodes, [rule_builder()])), facts_obj)
    assert _node_ids(decision) == ["n2"]
    assert len(logs.records) == 1
    warning = logs.records[0]
    assert "rule_id=bad" in warning
    assert expected_reason in warning
    assert "target_node_ids=['n1']" in warning


def test_invalid_completion_blocks_only_that_node(monkeypatch: pytest.MonkeyPatch) -> None:
    """节点 completion 非法：只告警停推该节点，独立节点照常出卡。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1, completion="MANUAL"),
        _node("n2", journey_id="j1", stage_id="s1", title="独立节点", order=2),
    ]
    facts_obj = _facts_for([_task_row("n1"), _task_row("n2")])
    decision = _decision(snapshot(_config(nodes)), facts_obj)
    assert _node_ids(decision) == ["n2"]
    assert logs.records == ["预测 03 节点 completion 非法，已停推：node_id=n1 completion=MANUAL"]


def test_missing_target_node_in_rule_only_warns_and_keeps_independent_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """规则目标节点不存在：告警并忽略该目标，不影响其它节点。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n2", journey_id="j1", stage_id="s1", title="独立节点", order=2),
    ]
    rule = _rule("ghost_rule", "UNLOCK_TASK", ["ghost"], [_group([_cond("region", "eq", "上海")])])
    facts_obj = _facts_for([_task_row("n1"), _task_row("n2")])
    decision = _decision(snapshot(_config(nodes, [rule])), facts_obj)
    assert _node_ids(decision) == ["n1", "n2"]
    assert logs.records == [
        "预测 03 规则目标节点不存在，已忽略：rule_id=ghost_rule target_node_id=ghost"
    ]


@pytest.mark.parametrize(
    ("field", "op", "value"),
    [
        ("due", "ge", "today"),
        ("task", "eq", "pending"),
        ("journey", "eq", "active"),
        ("progress", "ge", 0),
        ("stage", "eq", "current"),
    ],
)
def test_missing_ref_blocks_target_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    op: str,
    value: Any,
) -> None:
    """五类引用字段缺少 ``ref``：告警并停推规则目标节点。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(_field_snapshot(_cond(field, op, value)), _field_facts())
    assert _node_ids(decision) == ["n2"]
    assert len(logs.records) == 1
    assert "rule_id=r" in logs.records[0]
    assert f"字段 {field} 缺少 ref" in logs.records[0]


@pytest.mark.parametrize(
    ("field", "op", "value"),
    [
        ("due", "ge", "today"),
        ("task", "eq", "pending"),
        ("journey", "eq", "active"),
        ("progress", "ge", 0),
        ("stage", "eq", "current"),
    ],
)
def test_nonexistent_ref_target_blocks_target_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    op: str,
    value: Any,
) -> None:
    """五类引用目标不存在：告警并停推规则目标节点。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(
        _field_snapshot(_cond(field, op, value, ref="ghost")),
        _field_facts(),
    )
    assert _node_ids(decision) == ["n2"]
    assert len(logs.records) == 1
    assert "rule_id=r" in logs.records[0]
    assert f"字段 {field} 引用" in logs.records[0]
    assert "不存在 ref=ghost" in logs.records[0]


def test_ambiguous_node_id_blocks_rule_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """节点 ID 快照内重复：引用该节点的条件告警并停推目标节点。"""
    logs = _install_logger(monkeypatch)
    nodes = _field_nodes() + [
        _node("dup", journey_id="j1", stage_id="s1", title="重复一", order=4),
        _node("dup", journey_id="j1", stage_id="s1", title="重复二", order=5),
    ]
    rule = _rule("r", "UNLOCK_TASK", ["n1"], [_group([_cond("task", "eq", "pending", ref="dup")])])
    decision = _decision(snapshot(_config(nodes, [rule])), _field_facts())
    assert _node_ids(decision) == ["n2"]
    assert any("节点 ID 重复，取首条：node_id=dup" in line for line in logs.records)
    assert any("字段 task 引用节点重名 ref=dup" in line for line in logs.records)


def test_ambiguous_template_id_blocks_rule_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """旅程模板 ID 重复：引用该模板的条件告警并停推目标节点。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "旅程一",
            "stages": [{"id": "s1", "name": "测试阶段", "order": 1}],
        },
        {
            "id": "j1",
            "name": "旅程二",
            "stages": [{"id": "s9", "name": "另一阶段", "order": 1}],
        },
    ]
    rule = _rule("r", "UNLOCK_TASK", ["n1"], [_group([_cond("journey", "eq", "active", ref="j1")])])
    decision = _decision(
        snapshot(_config(_field_nodes(), [rule], journeys=journeys)),
        _field_facts(),
    )
    assert _node_ids(decision) == ["n2"]
    assert any("旅程模板 ID 重复，取首条：journey_id=j1" in line for line in logs.records)
    assert any("字段 journey 引用模板重名 ref=j1" in line for line in logs.records)


def test_ambiguous_stage_id_blocks_rule_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨模板阶段 ID 重复：引用该阶段的条件告警并停推目标节点。"""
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
            "stages": [{"id": "s1", "name": "同阶段", "order": 1}],
        },
    ]
    rule = _rule("r", "UNLOCK_TASK", ["n1"], [_group([_cond("stage", "eq", "current", ref="s1")])])
    decision = _decision(
        snapshot(_config(_field_nodes(), [rule], journeys=journeys)),
        _field_facts(),
    )
    assert _node_ids(decision) == ["n2"]
    assert any("字段 stage 引用阶段重名 ref=s1" in line for line in logs.records)


def test_two_level_fold_has_no_and_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """组内与组间都左折叠：``T OR T AND F`` 按左结合为假，无 AND 优先。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n2", journey_id="j1", stage_id="s1", title="独立节点", order=2),
    ]
    rule = _rule(
        "fold",
        "UNLOCK_TASK",
        ["n1"],
        [
            _group(
                [
                    _cond("region", "eq", "上海", join="AND"),
                    _cond("position", "eq", "Sales", join="OR"),
                    _cond("position", "eq", "Engineer", join="AND"),
                ]
            )
        ],
    )
    facts_obj = _facts_for([_task_row("n1"), _task_row("n2")])
    decision = _decision(snapshot(_config(nodes, [rule])), facts_obj)
    assert _node_ids(decision) == ["n2"]
    assert logs.records == []


def test_group_fold_also_uses_left_association(monkeypatch: pytest.MonkeyPatch) -> None:
    """组间折叠同样无 AND 优先：``(T OR F) AND F`` 为假。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n2", journey_id="j1", stage_id="s1", title="独立节点", order=2),
    ]
    rule = _rule(
        "fold",
        "UNLOCK_TASK",
        ["n1"],
        [
            _group([_cond("region", "eq", "上海")], join="AND"),
            _group([_cond("position", "eq", "Engineer")], join="OR"),
            _group([_cond("days", "ge", 100)], join="AND"),
        ],
    )
    facts_obj = _facts_for([_task_row("n1"), _task_row("n2")])
    decision = _decision(snapshot(_config(nodes, [rule])), facts_obj)
    assert _node_ids(decision) == ["n2"]
    assert logs.records == []


def test_device_rule_is_evaluated_per_device_then_ored(monkeypatch: pytest.MonkeyPatch) -> None:
    """整条设备规则逐台求值后取或：跨设备拼接条件不命中，单台满足才命中。"""
    logs = _install_logger(monkeypatch)
    nodes = [_node("n1", journey_id="j1", stage_id="s1", title="设备节点", order=1)]
    rule = _rule(
        "ipad",
        "UNLOCK_TASK",
        ["n1"],
        [_group([_cond("deviceType", "eq", "iPad"), _cond("deviceStatus", "eq", "已发放", join="AND")])],
    )
    snap = snapshot(_config(nodes, [rule]))
    split_devices = [
        {"device_ref": "d1", "type": "iPad", "status": "待发放", "issued_on": "2026-12-10", "received_on": ""},
        {"device_ref": "d2", "type": "电脑", "status": "已发放", "issued_on": "2026-12-10", "received_on": ""},
    ]
    split = _decision(snap, _facts_for([_task_row("n1")], devices=split_devices))
    assert _node_ids(split) == []
    assert _decision(snap, _facts_for([_task_row("n1")], devices=[]))["cards"] == []
    matched = _decision(
        snap,
        _facts_for(
            [_task_row("n1")],
            devices=[
                *split_devices,
                {"device_ref": "d3", "type": "iPad", "status": "已发放", "issued_on": "2026-12-10", "received_on": ""},
            ],
        ),
    )
    assert _node_ids(matched) == ["n1"]
    assert logs.records == []


def test_parent_dependency_forces_lock_even_when_unlock_rule_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """父节点未完成时即使自身解锁条件满足也不可推荐；父完成后才出卡。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("parent", journey_id="j1", stage_id="s1", title="前置节点", order=1),
        _node(
            "child",
            journey_id="j1",
            stage_id="s1",
            title="后续节点",
            parent_ids=["parent"],
            order=2,
        ),
    ]
    rule = _rule("r", "UNLOCK_TASK", ["child"], [_group([_cond("region", "eq", "上海")])])
    snap = snapshot(_config(nodes, [rule]))
    locked = _decision(snap, _facts_for([_task_row("parent"), _task_row("child")]))
    assert _node_ids(locked) == ["parent"]
    assert locked["journeys"][0]["reason"].endswith("其中「后续节点」等待前置任务尚未完成。")
    unlocked = _decision(
        snap,
        _facts_for([_task_row("parent", completed=True), _task_row("child")]),
    )
    assert _node_ids(unlocked) == ["child"]
    assert unlocked["cards"][0]["reason"] == "已满足办理条件"
    assert logs.records == []


def test_unknown_template_instance_is_skipped_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """04 旅程模板不在 03：告警并跳过该实例，不影响已存在实例。"""
    logs = _install_logger(monkeypatch)
    snap = snapshot(
        _config(
            [_node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1)],
        )
    )
    facts_obj = facts(
        facts_data(
            journeys=[
                {"instance_id": "ji1", "template_id": "j1"},
                {"instance_id": "ji2", "template_id": "ghost"},
            ],
            tasks=[_task_row("n1", task_ref="t1")],
        )
    )
    decision = _decision(snap, facts_obj)
    assert [item["journey_instance_id"] for item in decision["journeys"]] == ["ji1"]
    assert _node_ids(decision) == ["n1"]
    assert logs.records == [
        "预测 04 旅程模板不在 03，已跳过实例：instance_id=ji2 template_id=ghost"
    ]


def test_task_node_not_in_template_is_ignored_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """04 任务节点不存在或不属于所属实例模板：告警忽略该任务且不计分。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {"id": "j1", "name": "旅程一", "stages": [{"id": "s1", "name": "测试阶段", "order": 1}]},
        {"id": "j2", "name": "旅程二", "stages": [{"id": "s2", "name": "别处阶段", "order": 1}]},
    ]
    nodes = [
        _node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1),
        _node("n_other", journey_id="j2", stage_id="s2", title="别模板节点", order=1),
    ]
    snap = snapshot(_config(nodes, journeys=journeys))
    facts_obj = _facts_for(
        [
            _task_row("n1"),
            _task_row("ghost", task_ref="t-ghost"),
            _task_row("n_other", task_ref="t-other"),
        ]
    )
    decision = _decision(snap, facts_obj)
    assert _node_ids(decision) == ["n1"]
    assert any(
        "预测 04 任务节点不匹配，已忽略：task_ref=t-ghost journey_instance_id=ji1 node_id=ghost"
        == line
        for line in logs.records
    )
    assert any(
        "预测 04 任务节点不匹配，已忽略：task_ref=t-other journey_instance_id=ji1 node_id=n_other"
        == line
        for line in logs.records
    )


@pytest.mark.parametrize(
    ("first_completed", "second_completed", "welcome_visible"),
    [(True, False, False), (False, True, True)],
    ids=["first-completed", "first-incomplete"],
)
def test_duplicate_task_takes_first_row_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    first_completed: bool,
    second_completed: bool,
    welcome_visible: bool,
) -> None:
    """同一（实例、节点）任务重复：告警并只采用首条的 completed 事实。"""
    logs = _install_logger(monkeypatch)
    snap = snapshot(
        _config([_node("n1", journey_id="j1", stage_id="s1", title="目标节点", order=1)])
    )
    facts_obj = _facts_for(
        [
            _task_row("n1", completed=first_completed, task_ref="t-first"),
            _task_row("n1", completed=second_completed, task_ref="t-second"),
        ]
    )
    decision = _decision(snap, facts_obj)
    assert ("n1" in _node_ids(decision)) is welcome_visible
    assert logs.records == [
        "预测 04 同一节点任务重复，取首条：journey_instance_id=ji1 node_id=n1"
    ]


def test_node_without_task_is_not_carded_or_scored(monkeypatch: pytest.MonkeyPatch) -> None:
    """03 有节点而 04 无任务：不出卡且不计入分母，完成判定只看可匹配任务。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="任务 A", order=1),
        _node("b", journey_id="j1", stage_id="s1", title="任务 B", order=2),
    ]
    snap = snapshot(_config(nodes))
    facts_obj = _facts_for([_task_row("a", completed=True)])
    decision = _decision(snap, facts_obj)
    assert _node_ids(decision) == []
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": [],
            "completed": True,
            "reason": "所有必需任务均已完成。",
        }
    ]
    assert decision["gaps"] == []
    assert logs.records == []


def test_scoring_required_only_floor_and_earliest_incomplete_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有必需项只计必需项、可选不计；2/3 向下取整 66；当前阶段取最早未完成计分阶段。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "测试旅程",
            "stages": [
                {"id": "s2", "name": "第一周", "order": 2},
                {"id": "s1", "name": "入职首日", "order": 1},
            ],
        }
    ]
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="任务 A", order=1),
        _node("b", journey_id="j1", stage_id="s1", title="任务 B", order=2),
        _node("c", journey_id="j1", stage_id="s2", title="任务 C", order=3),
        _node("opt", journey_id="j1", stage_id="s2", title="可选任务", order=4, required=False),
    ]
    rule = _rule(
        "gate",
        "UNLOCK_TASK",
        ["b"],
        [
            _group(
                [
                    _cond("progress", "eq", 66, ref="j1"),
                    _cond("journey", "eq", "active", ref="j1", join="AND"),
                ]
            )
        ],
    )
    snap = snapshot(_config(nodes, [rule], journeys=journeys))
    facts_obj = _facts_for(
        [
            _task_row("a", completed=True),
            _task_row("b"),
            _task_row("c", completed=True),
            _task_row("opt"),
        ]
    )
    decision = _decision(snap, facts_obj)
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["s1"],
            "completed": False,
            "reason": "入职首日必需任务尚未完成。",
        }
    ]
    assert "b" in _node_ids(decision)
    assert decision["gaps"] == []
    assert logs.records == []


def test_journey_completed_when_required_done_even_if_optional_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """必需项全完成即 completed=true / progress=100 / 阶段空，可选未完成不阻塞。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="必需任务", order=1),
        _node("opt", journey_id="j1", stage_id="s1", title="可选任务", order=2, required=False),
    ]
    rule = _rule(
        "gate",
        "UNLOCK_TASK",
        ["opt"],
        [
            _group(
                [
                    _cond("journey", "eq", "completed", ref="j1"),
                    _cond("progress", "eq", 100, ref="j1", join="AND"),
                ]
            )
        ],
    )
    snap = snapshot(_config(nodes, [rule]))
    facts_obj = _facts_for([_task_row("a", completed=True), _task_row("opt")])
    decision = _decision(snap, facts_obj)
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": [],
            "completed": True,
            "reason": "所有必需任务均已完成。",
        }
    ]
    assert _node_ids(decision) == ["opt"]
    assert decision["gaps"] == []
    assert logs.records == []


def test_journey_without_required_nodes_scores_all_applicable_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无必需项时计全部适用任务：1/2 完成进度 50 且 active，条件可命中。"""
    logs = _install_logger(monkeypatch)
    nodes = [
        _node("a", journey_id="j1", stage_id="s1", title="任务 A", order=1, required=False),
        _node("b", journey_id="j1", stage_id="s1", title="任务 B", order=2, required=False),
    ]
    rule = _rule(
        "gate",
        "UNLOCK_TASK",
        ["b"],
        [
            _group(
                [
                    _cond("progress", "eq", 50, ref="j1"),
                    _cond("journey", "eq", "active", ref="j1", join="AND"),
                ]
            )
        ],
    )
    snap = snapshot(_config(nodes, [rule]))
    facts_obj = _facts_for([_task_row("a", completed=True), _task_row("b")])
    decision = _decision(snap, facts_obj)
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["s1"],
            "completed": False,
            "reason": "测试阶段必需任务尚未完成。",
        }
    ]
    assert _node_ids(decision) == ["b"]
    assert logs.records == []


def test_empty_journey_returns_zero_progress_no_stage_and_empty_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空旅程 / 无计分项：current_stage_ids=[]、completed=false、固定空旅程原因。"""
    logs = _install_logger(monkeypatch)
    nodes = [_node("a", journey_id="j1", stage_id="s1", title="无任务节点", order=1)]
    snap = snapshot(_config(nodes))
    decision = _decision(snap, _facts_for([]))
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": [],
            "completed": False,
            "reason": "当前旅程暂无计分任务。",
        }
    ]
    assert decision["cards"] == []
    assert decision["gaps"] == []
    assert logs.records == []


def test_stage_order_tie_breaks_by_template_array_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """同 order 阶段按模板数组顺序取最早未完成阶段。"""
    logs = _install_logger(monkeypatch)
    journeys = [
        {
            "id": "j1",
            "name": "测试旅程",
            "stages": [
                {"id": "s_b", "name": "阶段 B", "order": 1},
                {"id": "s_a", "name": "阶段 A", "order": 1},
            ],
        }
    ]
    nodes = [
        _node("b_node", journey_id="j1", stage_id="s_a", title="A 节点", order=1),
        _node("a_node", journey_id="j1", stage_id="s_b", title="B 节点", order=2),
    ]
    snap = snapshot(_config(nodes, journeys=journeys))
    decision = _decision(snap, _facts_for([_task_row("a_node"), _task_row("b_node")]))
    assert decision["journeys"][0]["current_stage_ids"] == ["s_b"]
    assert decision["journeys"][0]["reason"] == "阶段 B必需任务尚未完成。"
    assert logs.records == []
