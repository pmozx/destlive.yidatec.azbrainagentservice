"""`/v3/dec` 请求结构化观测与规则告警的 HTTP 级回归测试。

每次 01 / 02 请求（成功、失败、回放、02 无卡）都必须恰好收尾一行观测日志，字段齐全且只含
标识与计数；规则停推告警必须带规则编号与节点编号。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.agents import PURPOSE_DEC_ANSWER, SceneAssets, build_profile
from app.modules.predict.dec import answer as answer_module
from app.modules.predict.dec import facts as facts_module
from app.modules.predict.dec import observability as obs_module
from app.modules.predict.dec.observability import DEC_OBSERVE_TAG
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    RecordingLogger,
    config_data,
    config_envelope,
    expected_open_first_body,
    facts_data,
    facts_envelope,
)
from tests.modules_api.predict.dec_support import (
    CHAT_MESSAGE,
    CHAT_REQUEST_ID,
    EVENT_ID,
    EVENT_REQUEST_ID,
    REQUEST_ID,
    DecEndpointEnv,
    chat_payload,
    dec_environment,
    event_payload,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
    post_dec_event,
    signed_headers,
)


class _ObservationRecorder:
    """替身观测 logger：按前缀拆出结构化字段字典与普通日志行。"""

    def __init__(self) -> None:
        self.fields: list[dict[str, Any]] = []
        self.lines: list[str] = []

    def _record(self, message: str, args: tuple[Any, ...]) -> None:
        if len(args) == 2 and args[0] == DEC_OBSERVE_TAG:
            self.fields.append(dict(args[1]))
            return
        try:
            self.lines.append(message.format(*args))
        except (IndexError, KeyError, ValueError):
            self.lines.append(message)

    def info(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 info 级观测行。"""
        self._record(message, args)

    def warning(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 warning 级日志（观测模块不使用，占位保持 logger 面）。"""
        self._record(message, args)

    def error(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 error 级日志（观测模块不使用，占位保持 logger 面）。"""
        self._record(message, args)


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个观测用例独占空缓存、内存台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


@pytest.fixture
def observed(monkeypatch: pytest.MonkeyPatch) -> _ObservationRecorder:
    """捕获观测模块的 logger 输出。"""
    recorder = _ObservationRecorder()
    monkeypatch.setattr(obs_module, "logger", recorder)
    return recorder


async def test_home_request_logs_single_complete_observation(
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """01 HOME 成功（默认降级话术）：恰好一行，字段与计数逐项对齐。"""
    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert len(observed.fields) == 1
    fields = observed.fields[0]
    assert fields["request_id"] == REQUEST_ID
    assert fields["event_id"] is None
    assert fields["config_version"] == CONFIG_VERSION
    assert fields["facts_ref"] == FACTS_REF_OPEN_FIRST
    assert fields["scene"] == "HOME"
    assert isinstance(fields["outbound_ms"], int) and fields["outbound_ms"] >= 0
    assert fields["cache_hit"] is False
    assert fields["retry_count"] == 0
    assert fields["rule_hits"] == 1, "首登只命中 account 规则"
    assert fields["card_count"] == 2
    assert fields["answer_source"] == "fallback"
    assert fields["result_code"] == "OK"
    assert fields["http_status"] == 200


async def test_chat_observation_never_contains_message_or_card_text(
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """CHAT 请求的观测行只含标识与计数，不含消息原文、卡片文本与员工档案。"""
    response = await post_dec(chat_payload(selected_task_ref="t2"))

    assert response.status_code == 200
    fields = observed.fields[0]
    assert fields["scene"] == "CHAT"
    assert fields["card_count"] == 1
    assert fields["rule_hits"] == 1
    serialized = str(fields) + "\n".join(observed.lines)
    for forbidden in (
        CHAT_MESSAGE,
        "Authenticator 配置",
        "按指引绑定 K 账号",
        "销售部",
        "华东区",
        "Sales",
        "上海",
        "2026-12-13",
        "ACTIVE",
    ):
        assert forbidden not in serialized, f"观测日志泄露敏感内容 {forbidden!r}"


async def test_second_request_reports_config_cache_hit_and_02_fields(
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """同版本第二次请求 cache_hit=True；02 观测行带 event_id 且场景为 HOME。"""
    first = await post_dec(home_payload())
    second = await post_dec_event(event_payload())

    assert first.status_code == 200
    assert second.status_code == 200
    assert len(observed.fields) == 2
    assert observed.fields[0]["cache_hit"] is False
    fields = observed.fields[1]
    assert fields["cache_hit"] is True
    assert fields["request_id"] == EVENT_REQUEST_ID
    assert fields["event_id"] == EVENT_ID
    assert fields["scene"] == "HOME"
    assert fields["card_count"] == 2
    assert fields["answer_source"] == "fallback"
    assert fields["result_code"] == "OK"


async def test_model_answer_records_source_model(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """话术由模型生成时观测行话术来源为 model。"""

    class _Runtime:
        async def scene(self, key: str) -> SceneAssets:
            return SceneAssets(
                key=key,
                purpose=PURPOSE_DEC_ANSWER,
                graph=False,
                template=SimpleNamespace(render=lambda overrides=None: "骨架"),
                profile=build_profile(
                    PURPOSE_DEC_ANSWER,
                    key="deepseek-v4-flash",
                    model="deepseek-v4-flash",
                ),
                model_key="deepseek-v4-flash",
            )

    class _Model:
        async def ainvoke(self, _messages: list[Any]) -> Any:
            return SimpleNamespace(content="模型话术。")

    class _Client:
        def chat_model(self, _profile: Any) -> _Model:
            return _Model()

    monkeypatch.setattr(answer_module, "get_agent_runtime", lambda: _Runtime())
    monkeypatch.setattr(answer_module, "get_llm_client", lambda: _Client())

    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert response.json()["answer"] == "模型话术。"
    assert observed.fields[0]["answer_source"] == "model"
    assert observed.fields[0]["result_code"] == "OK"


async def test_retry_count_and_outbound_ms_are_recorded(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """04 出站一次 5xx 后重试成功：观测行 retry_count=1 且出站耗时非负。"""
    calls = {"facts": 0}

    async def flaky_facts(_request: httpx.Request) -> httpx.Response:
        calls["facts"] += 1
        if calls["facts"] < 2:
            return httpx.Response(500, json={"code": 500, "msg": "err"})
        return httpx.Response(200, json=facts_envelope())

    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(facts_module, "_sleep", fake_sleep)
    install_dec_transport(monkeypatch, make_dec_handler(facts=flaky_facts))

    response = await post_dec(home_payload())

    assert response.status_code == 200
    fields = observed.fields[0]
    assert fields["retry_count"] == 1
    assert isinstance(fields["outbound_ms"], int) and fields["outbound_ms"] >= 0


async def test_failure_paths_still_log_one_line_with_result_code(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """401 验签失败仍收尾一行：带错误码与 HTTP 状态、无话术来源与计数。"""
    payload = chat_payload()
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = signed_headers(body, secret="wrong-secret")

    response = await post_dec(payload, body=body, headers=headers)

    assert response.status_code == 401
    assert len(observed.fields) == 1
    fields = observed.fields[0]
    assert fields["request_id"] == CHAT_REQUEST_ID
    assert fields["facts_ref"] == FACTS_REF_OPEN_FIRST
    assert fields["scene"] == "CHAT"
    assert fields["answer_source"] is None
    assert fields["card_count"] == 0
    assert fields["rule_hits"] == 0
    assert fields["result_code"] == "INVALID_SIGNATURE"
    assert fields["http_status"] == 401
    assert CHAT_MESSAGE not in str(fields)


async def test_type2_shortcut_and_config_not_found_log_result_codes(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """type=2 与配置不存在：结果码对应 SHORTCUT_UNAVAILABLE / CONFIG_NOT_FOUND。"""
    shortcut = await post_dec(home_payload(request_id="req-shortcut", type=2))
    assert shortcut.status_code == 503
    install_dec_transport(monkeypatch, make_dec_handler(config=config_envelope(code=404)))
    missing = await post_dec(home_payload(request_id="req-missing"))

    assert missing.status_code == 404
    assert len(observed.fields) == 2
    assert observed.fields[0]["result_code"] == "SHORTCUT_UNAVAILABLE"
    assert observed.fields[0]["http_status"] == 503
    assert observed.fields[0]["answer_source"] is None
    assert observed.fields[1]["result_code"] == "CONFIG_NOT_FOUND"
    assert observed.fields[1]["http_status"] == 404
    assert observed.fields[1]["cache_hit"] is False


async def test_02_without_cards_logs_zero_counts_and_no_answer_source(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """02 无卡不调话术：卡片数 0、话术来源 None、结果码 OK。"""
    all_done = facts_data(completed=("welcome", "mfa", "password", "tools", "receipt"))
    install_dec_transport(monkeypatch, make_dec_handler(facts=facts_envelope(all_done)))

    response = await post_dec_event(event_payload())

    assert response.status_code == 200
    assert response.json()["cards"] == []
    assert response.json()["answer"] == ""
    fields = observed.fields[0]
    assert fields["event_id"] == EVENT_ID
    assert fields["card_count"] == 0
    assert fields["rule_hits"] == 0
    assert fields["answer_source"] is None
    assert fields["result_code"] == "OK"


async def test_replay_requests_log_receipt_card_counts(
    dec_env: DecEndpointEnv,
    observed: _ObservationRecorder,
) -> None:
    """01 / 02 幂等回放也各一行：从回执响应体补齐卡片数与规则命中数，话术来源 None。"""
    first_chat = await post_dec(home_payload())
    replay_chat = await post_dec(home_payload())
    first_event = await post_dec_event(event_payload())
    replay_event = await post_dec_event(
        event_payload(request_id="req-ev-2", facts_ref="00000000-0000-4000-8000-000000000099")
    )

    assert first_chat.status_code == replay_chat.status_code == 200
    assert first_event.status_code == replay_event.status_code == 200
    assert len(observed.fields) == 4
    chat_replay = observed.fields[1]
    assert chat_replay["result_code"] == "OK"
    assert chat_replay["card_count"] == 2
    assert chat_replay["rule_hits"] == 1
    assert chat_replay["answer_source"] is None
    event_replay = observed.fields[3]
    assert event_replay["event_id"] == EVENT_ID
    assert event_replay["card_count"] == 2
    assert event_replay["rule_hits"] == 1
    assert event_replay["answer_source"] is None


async def test_observation_log_failure_does_not_break_response(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """观测 logger 抛异常时接口照常返回 200 与完整判定。"""

    class _Boom:
        def info(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("sandbox sink 挂了")

    monkeypatch.setattr(obs_module, "logger", _Boom())

    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)


@pytest.mark.parametrize(
    ("case", "rules", "employee", "expect_invalid_target"),
    [
        (
            "compile-invalid",
            [
                {
                    "id": "bad-rule",
                    "version": 1,
                    "action": "UNLOCK_TASK",
                    "target_node_ids": ["mfa"],
                    "groups": [
                        {
                            "join": "AND",
                            "conditions": [
                                {"join": "AND", "field": "unknownField", "op": "eq", "value": "x"}
                            ],
                        }
                    ],
                }
            ],
            None,
            "target_node_ids=['mfa']",
        ),
        (
            "runtime-invalid-status",
            [
                {
                    "id": "status-rule",
                    "version": 1,
                    "action": "UNLOCK_TASK",
                    "target_node_ids": ["mfa"],
                    "groups": [
                        {
                            "join": "AND",
                            "conditions": [
                                {"join": "AND", "field": "status", "op": "eq", "value": "在职"}
                            ],
                        }
                    ],
                }
            ],
            {"employment_status": "离职"},
            "target_node_ids=['mfa']",
        ),
    ],
    ids=["compile-invalid", "runtime-invalid-status"],
)
async def test_rule_warnings_carry_rule_id_and_node_id(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case: str,
    rules: list[dict[str, Any]],
    employee: dict[str, Any] | None,
    expect_invalid_target: str,
) -> None:
    """规则非法或运行期遇未约定状态：WARNING 带规则编号与目标节点编号（停推 mfa）。"""
    from app.modules.predict.dec import engine as engine_module

    logs = RecordingLogger()
    monkeypatch.setattr(engine_module, "logger", logs)
    cfg = config_data(rules=rules)
    fact = facts_data(employee=employee) if employee is not None else facts_data()
    install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(cfg), facts=facts_envelope(fact)),
    )

    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert [card["node_id"] for card in response.json()["cards"]] == ["welcome"]
    matching = [
        line for line in logs.records if "rule_id=" in line and expect_invalid_target in line
    ]
    assert matching, f"告警未同时带规则编号与节点编号：{logs.records}"
    expected_rule = "bad-rule" if case == "compile-invalid" else "status-rule"
    assert expected_rule in matching[0]
