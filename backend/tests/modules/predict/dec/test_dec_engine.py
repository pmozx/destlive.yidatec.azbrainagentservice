"""预测 03 确定性引擎单测：样例全集、CHAT 追问过滤与非法规则 / 状态值告警停推。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

from app.modules.predict.dec import engine as engine_module
from app.modules.predict.dec.engine import evaluate
from app.modules.predict.dec.schema import DecConfigSnapshot, DecFacts
from tests.modules.predict.dec_support import (
    CONFIRM_RECEIPT_ACTION,
    DEVICES_019,
    RecordingLogger,
    _cond,
    _group,
    _rule,
    card,
    config_data,
    default_nodes,
    default_rules,
    expected_chat_selected_body,
    expected_device_body,
    expected_open_first_body,
    expected_reopen_body,
    facts,
    facts_data,
    facts_device_data,
    facts_reopen_data,
    snapshot,
)


def _decision(
    snapshot_obj: DecConfigSnapshot,
    facts_obj: DecFacts,
    **kwargs: Any,
) -> dict[str, Any]:
    """执行一次判定并把 dataclass 结果转成可比较的普通字典。"""
    return asdict(evaluate(snapshot_obj, facts_obj, **kwargs))


def _node_ids(decision: dict[str, Any]) -> list[str]:
    """按卡片顺序取出节点 ID。"""
    return [item["node_id"] for item in decision["cards"]]


def _install_logger(monkeypatch: pytest.MonkeyPatch) -> RecordingLogger:
    """把引擎模块日志替换为采集桩。"""
    logs = RecordingLogger()
    monkeypatch.setattr(engine_module, "logger", logs)
    return logs


def test_home_open_first_matches_contract_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """017 首登 HOME：欢迎 + MFA 两张卡与入职首日旅程状态逐字对齐契约样例。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(snapshot(), facts())
    expected = expected_open_first_body()
    assert decision == {
        "journeys": expected["journeys"],
        "cards": expected["cards"],
        "gaps": ["前置任务尚未完成"],
    }
    assert logs.records == []


def test_home_reopen_after_mfa_completed(monkeypatch: pytest.MonkeyPatch) -> None:
    """018 同日重开：MFA 已完成不出卡，密码重置以父任务原因推荐。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(snapshot(), facts(facts_reopen_data()))
    expected = expected_reopen_body()
    assert decision == {
        "journeys": expected["journeys"],
        "cards": expected["cards"],
        "gaps": [],
    }
    assert logs.records == []


def test_home_week_one_with_device_matches_contract_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """019 第一周带设备：常用工具与 iPad 签收两张卡逐字对齐契约样例。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(snapshot(), facts(facts_device_data()))
    expected = expected_device_body()
    assert decision == {
        "journeys": expected["journeys"],
        "cards": expected["cards"],
        "gaps": [],
    }
    assert logs.records == []


@pytest.mark.parametrize(
    "devices",
    [
        [],
        [
            {
                "device_ref": "d-ipad",
                "type": "iPad",
                "status": "已发放",
                "issued_on": "2026-12-14",
                "received_on": "",
            }
        ],
    ],
    ids=["no-device", "sent-days-below-threshold"],
)
def test_device_rule_false_keeps_receipt_card_without_manual_action(
    monkeypatch: pytest.MonkeyPatch,
    devices: list[dict[str, Any]],
) -> None:
    """设备条件不满足：签收卡仍以父任务原因出现，但无命中规则与手动动作。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(snapshot(), facts(facts_device_data(devices=devices)))
    assert decision["cards"] == [
        expected_device_body()["cards"][0],
        card(
            stage_id="w1",
            node_id="receipt",
            task_ref="t5",
            title="iPad 签收",
            description="核对资产编号，收到 iPad 后确认签收。",
            reason="前置任务「首次触达用户」已完成",
            matched_rule_ids=[],
            actions=[],
        ),
    ]
    assert decision["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["w1"],
            "completed": False,
            "reason": "第一周必需任务尚未完成。其中「iPad 签收」等待设备尚未发放或签收。",
        }
    ]
    assert decision["gaps"] == ["设备尚未发放或签收"]
    assert logs.records == []


def test_chat_without_ref_returns_full_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """CHAT 未指定任务引用时返回与 HOME 相同的卡片全集。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(
        snapshot(),
        facts(),
        scene="CHAT",
        message="如何配置 Authenticator？",
    )
    expected = expected_open_first_body()
    assert decision["journeys"] == expected["journeys"]
    assert decision["cards"] == expected["cards"]
    assert decision["gaps"] == ["前置任务尚未完成"]
    assert logs.records == []


def test_chat_selected_task_ref_narrows_to_single_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """CHAT 指定 t2 时只保留 MFA 卡片，旅程状态保持全集口径。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(
        snapshot(),
        facts(),
        scene="CHAT",
        message="怎么绑定？",
        selected_task_ref="t2",
    )
    assert decision["cards"] == expected_chat_selected_body()["cards"]
    assert decision["journeys"] == expected_open_first_body()["journeys"]
    assert logs.records == []


def test_chat_unknown_task_ref_logs_warning_and_returns_empty_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CHAT 指定不存在的任务引用：返回空卡片并记一条告警。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(
        snapshot(),
        facts(),
        scene="CHAT",
        message="怎么办？",
        selected_task_ref="t9",
    )
    assert decision["cards"] == []
    assert decision["journeys"] == expected_open_first_body()["journeys"]
    assert logs.records == ["预测 01 CHAT 指定的任务引用不存在：task_ref=t9"]


def test_chat_known_but_unrecommended_task_ref_returns_empty_cards_without_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任务引用在事实中存在但当前不可推荐：返回空卡片且不记告警。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(
        snapshot(),
        facts(),
        scene="CHAT",
        message="签收怎么办？",
        selected_task_ref="t5",
    )
    assert decision["cards"] == []
    assert logs.records == []


def test_chat_task_ref_ignored_by_engine_logs_not_found_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CHAT 引用因实例 / 节点无效被忽略的 04 任务：按任务引用不存在告警并返回空卡片。"""
    logs = _install_logger(monkeypatch)
    orphan_task = {
        "task_ref": "t-orphan",
        "journey_instance_id": "ji-missing",
        "node_id": "welcome",
        "completed": False,
    }
    tasks = [*facts_data()["tasks"], orphan_task]
    decision = _decision(
        snapshot(),
        facts(facts_data(tasks=tasks)),
        scene="CHAT",
        message="怎么办？",
        selected_task_ref="t-orphan",
    )
    assert decision["cards"] == []
    assert logs.records == [
        "预测 04 任务所属旅程实例无效，已忽略：task_ref=t-orphan journey_instance_id=ji-missing",
        "预测 01 CHAT 指定的任务引用不存在：task_ref=t-orphan",
    ]


def test_home_ignores_selected_task_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOME 场景忽略 selected_task_ref，仍返回可推荐全集。"""
    logs = _install_logger(monkeypatch)
    decision = _decision(snapshot(), facts(), scene="HOME", selected_task_ref="t5")
    assert decision["cards"] == expected_open_first_body()["cards"]
    assert logs.records == []


@pytest.mark.parametrize(
    ("field", "op", "value", "missing_employee", "present_employee"),
    [
        ("position", "ne", "Sales", {"position": None}, {"position": "Other"}),
        ("region", "ne", "上海", {"region": "  "}, {"region": "北京"}),
        ("status", "eq", "在职", {"employment_status": None}, {"employment_status": "在职"}),
        ("accountStatus", "eq", "有效", {"account_status": None}, {"account_status": "有效"}),
        (
            "department",
            "out",
            "hr",
            {"department_ids": None},
            {"department_ids": ["sales"]},
        ),
        ("department", "out", "hr", {"department_ids": []}, {"department_ids": ["sales"]}),
        (
            "onboardDate",
            "ne",
            "2020-01-01",
            {"entry_date": None},
            {"entry_date": "2020-01-02"},
        ),
        ("days", "ge", 1, {"entry_date": None}, {"entry_date": "2026-12-13"}),
    ],
)
def test_missing_fact_values_always_evaluate_false(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    op: str,
    value: Any,
    missing_employee: dict[str, Any],
    present_employee: dict[str, Any],
) -> None:
    """缺失事实对 ne / out / 日期比较同样判假，恢复取值后才命中规则。"""
    logs = _install_logger(monkeypatch)
    rule = _rule("only", "UNLOCK_TASK", ["mfa"], [_group([_cond(field, op, value)])])
    snap = snapshot(config_data(rules=[rule]))
    missing = _decision(snap, facts(facts_data(employee=missing_employee)))
    present = _decision(snap, facts(facts_data(employee=present_employee)))
    assert "mfa" not in _node_ids(missing)
    assert "mfa" in _node_ids(present)
    assert logs.records == []


def test_invalid_completion_blocks_node_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """节点 completion 非法：停推该节点并记一条告警，其余节点照常出卡。"""
    logs = _install_logger(monkeypatch)
    nodes = default_nodes()
    for node in nodes:
        if node["id"] == "mfa":
            node["completion"] = "MANUAL"
    decision = _decision(snapshot(config_data(nodes=nodes)), facts())
    assert _node_ids(decision) == ["welcome"]
    assert logs.records == ["预测 03 节点 completion 非法，已停推：node_id=mfa completion=MANUAL"]


def test_invalid_rule_blocks_its_targets_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """规则编译期非法：停推其目标节点并记一条告警，不影响其它节点。"""
    logs = _install_logger(monkeypatch)
    rules = default_rules() + [
        _rule("bad", "UNLOCK_TASK", ["password"], [_group([_cond("foo", "eq", "x")])])
    ]
    decision = _decision(snapshot(config_data(rules=rules)), facts(facts_reopen_data()))
    assert _node_ids(decision) == ["welcome"]
    assert logs.records == [
        "预测 03 规则非法，已停推目标节点：rule_id=bad reason=未知字段 field=foo "
        "target_node_ids=['password']"
    ]


def test_unexpected_employment_status_blocks_rule_targets_at_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """运行期遇到未约定在职状态：停推该规则目标节点，其余规则照常判定。"""
    logs = _install_logger(monkeypatch)
    facts_obj = facts(
        facts_data(
            as_of="2026-12-16T09:00:00+08:00",
            completed=("welcome", "mfa", "password"),
            devices=DEVICES_019,
            employee={"employment_status": "ON_LEAVE"},
        )
    )
    decision = _decision(snapshot(), facts_obj)
    assert _node_ids(decision) == ["receipt"]
    assert decision["cards"][0]["matched_rule_ids"] == ["ipad"]
    assert decision["cards"][0]["actions"] == [CONFIRM_RECEIPT_ACTION]
    assert logs.records == [
        "预测 03 规则运行期非法，已停推目标节点：rule_id=mix "
        "reason=员工在职状态值未约定 target_node_ids=['tools']"
    ]
