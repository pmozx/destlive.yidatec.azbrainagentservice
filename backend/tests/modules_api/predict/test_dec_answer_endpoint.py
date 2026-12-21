"""话术生成接口级测试：``dec-answer`` 模型通道、只读视图与失败降级保持 200。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.agents import PURPOSE_DEC_ANSWER, SCENE_DEC_ANSWER, SceneAssets, build_profile
from app.core.agents.scenes import unavailable_error
from app.modules.predict.dec import answer as answer_module
from tests.modules.predict.dec_support import (
    RecordingLogger,
    expected_chat_selected_body,
    expected_event_open_first_body,
    expected_open_first_body,
)
from tests.modules_api.predict.dec_support import (
    CHAT_MESSAGE,
    CHAT_REQUEST_ID,
    EVENT_REQUEST_ID,
    REQUEST_ID,
    DecEndpointEnv,
    chat_payload,
    dec_environment,
    event_payload,
    home_payload,
    post_dec,
    post_dec_event,
)


class _RecordingTemplate:
    """模板替身：记录渲染变量并返回固定骨架。"""

    def __init__(self, rendered: str = "【渲染骨架】") -> None:
        self.rendered = rendered
        self.render_calls: list[dict[str, Any] | None] = []

    def render(self, overrides: dict[str, Any] | None = None) -> str:
        """记录本轮渲染变量后返回固定骨架。"""
        self.render_calls.append(overrides)
        return self.rendered


class _FakeRuntime:
    """场景运行时替身：记录取用键并返回资产或抛出场景不可用。"""

    def __init__(self, assets: SceneAssets | None = None, error: Exception | None = None) -> None:
        self.assets = assets
        self.error = error
        self.keys: list[str] = []

    async def scene(self, key: str) -> SceneAssets:
        """记录场景键后返回资产或抛出预置错误。"""
        self.keys.append(key)
        if self.error is not None:
            raise self.error
        assert self.assets is not None
        return self.assets


class _FakeModel:
    """对话模型替身：记录消息并按预置结果响应。"""

    def __init__(self, outcome: Any, calls: list[list[Any]]) -> None:
        self.outcome = outcome
        self.calls = calls

    async def ainvoke(self, messages: list[Any]) -> Any:
        """记录本次消息后按预置结果响应。"""
        self.calls.append(messages)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _FakeClient:
    """模型调用面替身：记录档案并返回普通对话模型替身。"""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.profiles: list[Any] = []
        self.calls: list[list[Any]] = []

    def chat_model(self, profile: Any) -> _FakeModel:
        """记录档案并返回绑定预置结果的假模型。"""
        self.profiles.append(profile)
        return _FakeModel(self.outcome, self.calls)


def _response(content: Any) -> SimpleNamespace:
    """模型响应替身：只带 ``content`` 字段。"""
    return SimpleNamespace(content=content)


def _assets(template: _RecordingTemplate | None = None) -> SceneAssets:
    """构造 dec-answer 场景资产。"""
    return SceneAssets(
        key=SCENE_DEC_ANSWER,
        purpose=PURPOSE_DEC_ANSWER,
        graph=False,
        template=template or _RecordingTemplate(),
        profile=build_profile(
            PURPOSE_DEC_ANSWER,
            key="deepseek-v4-flash",
            model="deepseek-v4-flash",
        ),
        model_key="deepseek-v4-flash",
    )


def _install_answer(
    monkeypatch: pytest.MonkeyPatch,
    *,
    outcome: Any = None,
    runtime_error: Exception | None = None,
) -> tuple[_RecordingTemplate, _FakeRuntime, _FakeClient, RecordingLogger]:
    """替换场景运行时、模型调用面与日志出口，返回替身供断言。"""
    template = _RecordingTemplate()
    runtime = _FakeRuntime(
        assets=None if runtime_error is not None else _assets(template),
        error=runtime_error,
    )
    client = _FakeClient(_response(" 模型回答。 ") if outcome is None else outcome)
    logs = RecordingLogger()
    monkeypatch.setattr(answer_module, "get_agent_runtime", lambda: runtime)
    monkeypatch.setattr(answer_module, "get_llm_client", lambda: client)
    monkeypatch.setattr(answer_module, "logger", logs)
    return template, runtime, client, logs


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个接口用例独占空配置缓存、内存台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


async def test_home_model_answer_keeps_decision_and_view_excludes_private_fields(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """HOME 模型话术：只替换 answer，旅程 / 卡片原样，视图不含员工档案与请求标识。"""
    template, runtime, client, logs = _install_answer(
        monkeypatch,
        outcome=_response("  今天先完成欢迎指引并配置 Authenticator。 \n"),
    )

    response = await post_dec(home_payload())

    expected = expected_open_first_body(REQUEST_ID)
    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == "今天先完成欢迎指引并配置 Authenticator。"
    assert data["journeys"] == expected["journeys"]
    assert data["cards"] == expected["cards"]
    assert runtime.keys == [SCENE_DEC_ANSWER]
    assert template.render_calls == [{"language": "中文"}]
    assert len(client.profiles) == 1
    assert client.profiles[0].purpose == PURPOSE_DEC_ANSWER
    assert len(client.calls) == 1
    messages = client.calls[0]
    assert messages[0].content == "【渲染骨架】"
    view = json.loads(messages[1].content)
    assert view == {
        "scene": "HOME",
        "message": "",
        "selected_task_ref": None,
        "journeys": expected["journeys"],
        "cards": expected["cards"],
        "gaps": ["前置任务尚未完成"],
    }
    raw_view = messages[1].content
    for forbidden in (
        "sales",
        "east",
        "Sales",
        "销售部",
        "华东区",
        "上海",
        "2026-12-13",
        "ACTIVE",
        "request_id",
        "config_version",
        "facts_ref",
        "event_id",
        "progress",
        "device_ref",
    ):
        assert forbidden not in raw_view, f"只读视图不应包含 {forbidden}"
    assert any("source=model" in line for line in logs.records)
    _assert_answer_logs_clean(logs, expected)


async def test_chat_model_answer_view_carries_message_and_selected_ref(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """CHAT 指定任务：只读视图带消息原文与任务引用，日志不落消息与卡片文本。"""
    _, _, client, logs = _install_answer(monkeypatch, outcome=_response("  模型对话话术。 "))

    response = await post_dec(chat_payload(selected_task_ref="t2"))

    expected = expected_chat_selected_body(CHAT_REQUEST_ID)
    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == "模型对话话术。"
    assert data["journeys"] == expected["journeys"]
    assert data["cards"] == expected["cards"]
    view = json.loads(client.calls[0][1].content)
    assert view["scene"] == "CHAT"
    assert view["message"] == CHAT_MESSAGE
    assert view["selected_task_ref"] == "t2"
    assert view["cards"] == expected["cards"]
    assert any("source=model" in line for line in logs.records)
    for line in logs.records:
        assert CHAT_MESSAGE not in line
        assert "Authenticator 配置" not in line
        assert "按指引绑定 K 账号" not in line


async def test_event_model_answer_keeps_decision(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """02 有卡：模型只替换 answer，卡片 / 旅程 / event_id 与周期引用保持原样。"""
    _, runtime, client, logs = _install_answer(monkeypatch, outcome=_response("  模型事件话术。 "))

    response = await post_dec_event(event_payload())

    expected = expected_event_open_first_body(EVENT_REQUEST_ID)
    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == "模型事件话术。"
    assert data["journeys"] == expected["journeys"]
    assert data["cards"] == expected["cards"]
    assert data["event_id"] == expected["event_id"]
    assert runtime.keys == [SCENE_DEC_ANSWER]
    view = json.loads(client.calls[0][1].content)
    assert view["scene"] == "HOME"
    assert view["message"] == "" and view["selected_task_ref"] is None
    assert view["cards"] == expected["cards"]
    assert any("source=model" in line for line in logs.records)


@pytest.mark.parametrize("scenario", ["HOME", "CHAT", "EVENT"])
async def test_scene_unavailable_fallback_keeps_http_200_and_decision(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    scenario: str,
) -> None:
    """场景不可用降级：三类请求均返回 200、确定性话术，journeys / cards 原样。"""
    _, _, client, logs = _install_answer(
        monkeypatch,
        runtime_error=unavailable_error(SCENE_DEC_ANSWER),
    )
    if scenario == "HOME":
        response = await post_dec(home_payload())
        expected = expected_open_first_body(REQUEST_ID)
        expected_answer = "今天可以先办理：首次触达用户、Authenticator 配置。"
    elif scenario == "CHAT":
        response = await post_dec(chat_payload(selected_task_ref="t2"))
        expected = expected_chat_selected_body(CHAT_REQUEST_ID)
        expected_answer = "根据你的情况，可以先办理：Authenticator 配置。"
    else:
        response = await post_dec_event(event_payload())
        expected = expected_event_open_first_body(EVENT_REQUEST_ID)
        expected_answer = "推荐任务已更新：首次触达用户、Authenticator 配置。"

    assert response.status_code == 200
    data = response.json()
    assert data["answer"] == expected_answer
    assert data["journeys"] == expected["journeys"]
    assert data["cards"] == expected["cards"]
    assert client.calls == []
    assert any("source=fallback" in line for line in logs.records)
    _assert_answer_logs_clean(logs, expected)
    if scenario == "CHAT":
        for line in logs.records:
            assert CHAT_MESSAGE not in line


def _assert_answer_logs_clean(logs: RecordingLogger, expected: dict[str, Any]) -> None:
    """断言话术日志不含只读视图内容、消息原文、卡片文本与员工档案值。"""
    forbidden = [
        CHAT_MESSAGE,
        "销售部",
        "华东区",
        "Sales",
        "上海",
        "2026-12-13",
        "2026-12-13T09:00:00+08:00",
        "request_id",
        "config_version",
        "facts_ref",
        "event_id",
        "progress",
        "device_ref",
    ]
    for card in expected["cards"]:
        forbidden.extend([card["title"], card["description"]])
    for line in logs.records:
        for text in forbidden:
            assert text not in line, f"日志泄露敏感内容 {text!r}：{line}"
