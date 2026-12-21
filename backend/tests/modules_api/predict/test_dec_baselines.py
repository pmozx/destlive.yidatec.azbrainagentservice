"""契约 §10 六条业务验收基线的接口级端到端回归。

每条基线都从 HTTP 入口打到判定与话术输出：输入用评审样例 03 配置与 04 事实（017/018/019
及多旅程 / 跨员工构造），断言对外响应体字段逐项可核对。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_DEVICE,
    FACTS_REF_OPEN_FIRST,
    FACTS_REF_REOPEN,
    config_data,
    config_envelope,
    default_journeys,
    default_nodes,
    expected_device_body,
    expected_event_reopen_body,
    expected_open_first_body,
    facts_data,
    facts_device_data,
    facts_envelope,
    facts_open_first_data,
    facts_reopen_data,
)
from tests.modules_api.predict.dec_support import (
    EVENT_REQUEST_ID,
    REQUEST_ID,
    DecEndpointEnv,
    capture_audits,
    config_calls,
    dec_environment,
    event_detail,
    event_payload,
    facts_calls,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
    post_dec_event,
)

_BASELINE_FACTS_REF_B = "00000000-0000-4000-8000-000000000020"


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每条基线独占空缓存、内存台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


def _task(task_ref: str, node_id: str, *, instance: str, completed: bool = False) -> dict[str, Any]:
    """构造一条 04 任务实例。"""
    return {
        "task_ref": task_ref,
        "journey_instance_id": instance,
        "node_id": node_id,
        "completed": completed,
    }


async def test_baseline_1_first_open_returns_welcome_and_authenticator_cards(
    dec_env: DecEndpointEnv,
) -> None:
    """基线 1：首次登录同时返回欢迎指引与 Authenticator 配置卡片。"""
    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    cards = {item["node_id"]: item for item in response.json()["cards"]}
    assert list(cards) == ["welcome", "mfa"]
    assert cards["welcome"]["actions"] == [{"code": "COMPLETE_TASK", "label": "确认完成"}]
    assert cards["mfa"]["matched_rule_ids"] == ["account"]
    assert response.json()["answer"] == "今天可以先办理：首次触达用户、Authenticator 配置。"


async def test_baseline_2_after_mfa_binding_password_reset_card_is_unlocked(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """基线 2：完成 Authenticator 后事件决策返回密码重置卡片（前置 MFA 已完成）。"""
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(facts_reopen_data())),
    )

    response = await post_dec_event(
        event_payload(
            facts_ref=FACTS_REF_REOPEN,
            event=event_detail(type="TASK_COMPLETED", subject_ref="t2"),
        )
    )

    assert response.status_code == 200
    expected = expected_event_reopen_body(EVENT_REQUEST_ID)
    assert response.json() == expected
    node_ids = [card["node_id"] for card in response.json()["cards"]]
    assert node_ids == ["welcome", "password"]
    password = response.json()["cards"][1]
    assert password["reason"] == "前置任务「Authenticator 配置」已完成"
    assert password["actions"] == [{"code": "COMPLETE_TASK", "label": "确认完成"}]


async def test_baseline_3_first_day_completion_advances_to_first_week(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """基线 3：入职首日必需任务全部完成后旅程进入第一周。"""
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(facts_device_data())),
    )

    response = await post_dec(home_payload(facts_ref=FACTS_REF_DEVICE))

    assert response.status_code == 200
    assert response.json() == expected_device_body(REQUEST_ID)
    journey = response.json()["journeys"][0]
    assert journey["current_stage_ids"] == ["w1"]
    assert journey["completed"] is False
    assert [card["node_id"] for card in response.json()["cards"]] == ["tools", "receipt"]
    assert response.json()["cards"][0]["matched_rule_ids"] == ["mix"]
    assert response.json()["cards"][1]["matched_rule_ids"] == ["ipad"]


async def test_baseline_4_missing_device_facts_return_waiting_reason(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """基线 4：设备数据缺失时设备条件判假，负责人旅程返回等待原因且签收卡无动作。"""
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(facts_device_data(devices=[]))),
    )

    response = await post_dec(home_payload(facts_ref=FACTS_REF_DEVICE))

    assert response.status_code == 200
    body = response.json()
    assert body["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["w1"],
            "completed": False,
            "reason": "第一周必需任务尚未完成。其中「iPad 签收」等待设备尚未发放或签收。",
        }
    ]
    cards = {card["node_id"]: card for card in body["cards"]}
    assert list(cards) == ["tools", "receipt"]
    assert cards["tools"]["actions"] == [{"code": "COMPLETE_TASK", "label": "确认完成"}]
    assert cards["receipt"]["actions"] == []
    assert cards["receipt"]["matched_rule_ids"] == []
    assert cards["receipt"]["reason"] == "前置任务「首次触达用户」已完成"


async def test_baseline_5_repeated_event_displays_only_once(
    dec_env: DecEndpointEnv,
) -> None:
    """基线 5：同 event.id 同身份重复投递只展示一次（回放首次决定、只登记一次回执）。"""
    first = await post_dec_event(event_payload(request_id="req-ev-a"))
    second = await post_dec_event(event_payload(request_id="req-ev-b"))

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.headers.get("x-idempotent-replay") is None
    assert second.headers.get("x-idempotent-replay") == "true"
    assert first.json()["cards"] == second.json()["cards"]
    assert first.json()["journeys"] == second.json()["journeys"]
    assert first.json()["answer"] == second.json()["answer"]
    assert first.json()["event_id"] == second.json()["event_id"]
    assert len(config_calls(dec_env.calls)) == 1
    assert len(facts_calls(dec_env.calls)) == 2
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_baseline_6_parallel_journeys_and_employee_data_are_isolated(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """基线 6：同员工多旅程各自独立判定；不同员工请求各自实拉事实、互不串数据。"""
    capture_audits(monkeypatch)
    bank_node = {
        "id": "bank",
        "journey_id": "fin",
        "stage_id": "f1",
        "title": "银行卡登记",
        "required": True,
        "completion": "EMPLOYEE_CONFIRM",
        "parent_ids": [],
        "instructions": "登记工资卡。",
        "attachments": [],
        "order": 1,
        "due": "",
    }
    config = config_data(
        journeys=[
            *default_journeys(),
            {
                "id": "fin",
                "name": "财务准备",
                "department_scope": ["*"],
                "position_scope": ["*"],
                "stages": [{"id": "f1", "name": "报销准备", "order": 1}],
            },
        ],
        nodes=[*default_nodes(), bank_node],
    )
    facts_a = facts_data(
        facts_ref=FACTS_REF_OPEN_FIRST,
        employee={"region": "上海"},
        journeys=[
            {"instance_id": "ji-a", "template_id": "it"},
            {"instance_id": "ji-a-fin", "template_id": "fin"},
        ],
        tasks=[
            _task("ta1", "welcome", instance="ji-a"),
            _task("ta2", "mfa", instance="ji-a"),
            _task("ta3", "password", instance="ji-a"),
            _task("ta4", "tools", instance="ji-a"),
            _task("ta5", "receipt", instance="ji-a"),
            _task("ta-fin", "bank", instance="ji-a-fin"),
        ],
    )
    facts_b = facts_data(
        facts_ref=_BASELINE_FACTS_REF_B,
        employee={
            "region": "北京",
            "position": "Engineer",
            "department_path": ["研发部"],
            "department_ids": ["rd"],
        },
        journeys=[{"instance_id": "ji-b", "template_id": "it"}],
        tasks=[
            _task("tb1", "welcome", instance="ji-b"),
            _task("tb2", "mfa", instance="ji-b", completed=True),
            _task("tb3", "password", instance="ji-b"),
            _task("tb4", "tools", instance="ji-b"),
            _task("tb5", "receipt", instance="ji-b"),
        ],
    )

    async def facts_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(FACTS_REF_OPEN_FIRST):
            return httpx.Response(200, json=facts_envelope(facts_a))
        if request.url.path.endswith(_BASELINE_FACTS_REF_B):
            return httpx.Response(200, json=facts_envelope(facts_b))
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(config), facts=facts_handler),
    )

    first = await post_dec(home_payload(request_id="req-a"))
    second = await post_dec(home_payload(request_id="req-b", facts_ref=_BASELINE_FACTS_REF_B))

    assert first.status_code == 200
    assert second.status_code == 200
    body_a = first.json()
    body_b = second.json()
    assert len(config_calls(calls)) == 1, "03 同版本缓存命中"
    assert len(facts_calls(calls)) == 2, "04 每次请求实拉，禁止跨请求缓存"

    assert [item["journey_instance_id"] for item in body_a["journeys"]] == ["ji-a", "ji-a-fin"]
    assert [item["current_stage_ids"] for item in body_a["journeys"]] == [["d1"], ["f1"]]
    assert [card["node_id"] for card in body_a["cards"]] == ["welcome", "mfa", "bank"]
    assert body_a["facts_ref"] == FACTS_REF_OPEN_FIRST

    assert [item["journey_instance_id"] for item in body_b["journeys"]] == ["ji-b"]
    assert [item["current_stage_ids"] for item in body_b["journeys"]] == [["d1"]]
    assert [card["node_id"] for card in body_b["cards"]] == ["welcome", "password"]
    assert body_b["facts_ref"] == _BASELINE_FACTS_REF_B
    assert "ji-a" not in str(body_b)
    assert "ji-b" not in str(body_a)
    assert body_a["answer"] == "今天可以先办理：首次触达用户、Authenticator 配置、银行卡登记。"
    assert body_b["answer"] == "今天可以先办理：首次触达用户、密码重置。"
    # 引用样例常量，防止 fixture 默认值漂移导致基线数据与契约样例脱节
    assert facts_open_first_data()["config_version"] == CONFIG_VERSION
    assert facts_reopen_data()["facts_ref"] == FACTS_REF_REOPEN
