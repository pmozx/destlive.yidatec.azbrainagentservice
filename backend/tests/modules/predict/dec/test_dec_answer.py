"""预测话术生成单测：只读视图、场景调用、超时预算、五类降级与来源日志。

不连数据库、不连真实模型：场景运行时与模型调用面都由替身接管。覆盖六件事：

1. 系统消息是渲染后的模板骨架，人类消息是只读视图 JSON（无员工档案、设备明细、
   进度百分比与请求标识键）；
2. 普通 ``ainvoke`` 调用、只取纯文本并去空白，输出只作为 ``answer``；
3. 调用超时取 ``DEC_ANSWER_TIMEOUT`` 与整请求剩余预算的较小值；
4. 五类降级（场景不可用 / 模板渲染失败 / 模型超时或异常 / 响应非字符串 / 去空白空串）
   逐条回落确定性模板；
5. HOME / CHAT / 02 逐字降级文案矩阵与「超过 3 张追加等」；
6. 日志只记话术来源 ``model|fallback``，不落只读视图内容、``message`` 原文与卡片文本。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from app.config.path_conf import SCRIPT_DIR
from app.config.setting import settings
from app.core.agents import PURPOSE_DEC_ANSWER, SCENE_DEC_ANSWER, SceneAssets, build_profile
from app.core.agents.scenes import SceneUnavailableError
from app.modules.predict.dec import answer as answer_module
from app.modules.predict.dec.answer import fallback_answer, generate_answer
from app.modules.predict.dec.schema import CardAction, JourneyState, TaskCard
from app.modules.system.prompt_template.service import RenderedPrompt, render_template
from tests.modules.predict.dec_support import RecordingLogger

SENSITIVE_MESSAGE = "机密消息原文-如何配置"
SENSITIVE_TITLE = "敏感卡片标题"
SENSITIVE_DESCRIPTION = "敏感卡片说明-不得落日志"
SENSITIVE_GAP = "设备尚未发放或签收"


def _task(
    title: str,
    *,
    index: int = 1,
    description: str = "",
    actions: list[CardAction] | None = None,
) -> TaskCard:
    """构造一张任务卡：默认单旅程单阶段，可覆盖说明与动作。"""
    return TaskCard(
        type="TASK",
        journey_instance_id="ji1",
        stage_id="d1",
        node_id=f"n{index}",
        task_ref=f"t{index}",
        title=title,
        description=description,
        reason="已满足办理条件",
        matched_rule_ids=["r1"],
        actions=list(actions or []),
    )


def _journey(
    *,
    completed: bool = False,
    reason: str = "入职首日必需任务尚未完成。",
) -> JourneyState:
    """构造一条旅程状态。"""
    return JourneyState(
        journey_instance_id="ji1",
        current_stage_ids=[] if completed else ["d1"],
        completed=completed,
        reason=reason,
    )


def _response(content: Any) -> SimpleNamespace:
    """模型响应替身：只带 ``content`` 字段。"""
    return SimpleNamespace(content=content)


class _RecordingTemplate:
    """模板替身：记录渲染变量并返回预置骨架。"""

    def __init__(self, rendered: str = "【渲染后的模板骨架】") -> None:
        self.rendered = rendered
        self.render_calls: list[dict[str, Any] | None] = []

    def render(self, overrides: dict[str, Any] | None = None) -> str:
        """记录本轮渲染变量后返回预置骨架。"""
        self.render_calls.append(overrides)
        return self.rendered


class _FailingTemplate:
    """模板替身：每次渲染都抛错。"""

    def render(self, overrides: dict[str, Any] | None = None) -> str:
        """模拟模板渲染失败。"""
        raise RuntimeError("模板渲染失败")


class _FakeRuntime:
    """场景运行时替身：记录取用键并返回预置资产或抛错。"""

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


class _FakeChatModel:
    """对话模型替身：记录消息并按预置结果返回 / 抛错 / 等待。"""

    def __init__(self, outcome: Any, calls: list[list[Any]]) -> None:
        self.outcome = outcome
        self.calls = calls

    async def ainvoke(self, messages: list[Any]) -> Any:
        """记录本次消息后按预置结果响应。"""
        self.calls.append(messages)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if callable(self.outcome):
            return await self.outcome(messages)
        return self.outcome


class _FakeLlmClient:
    """模型调用面替身：记录档案并返回普通对话模型替身。"""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.profile_calls: list[Any] = []
        self.calls: list[list[Any]] = []

    def chat_model(self, profile: Any) -> _FakeChatModel:
        """记录场景档案并返回绑定预置结果的假模型。"""
        self.profile_calls.append(profile)
        return _FakeChatModel(self.outcome, self.calls)


def _assets(template: Any | None = None) -> SceneAssets:
    """构造 dec-answer 场景资产，模型档案使用真实用途投影。"""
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


def _seed_prompt() -> tuple[RenderedPrompt, str]:
    """从种子读取 dec_answer 模板，构造发布版对象与按默认变量渲染的期望正文。"""
    rows = json.loads((SCRIPT_DIR / "sbp_ai_system_prompt_template.json").read_text(encoding="utf-8"))
    row = next(item for item in rows if item["name"] == "dec_answer")
    rendered = render_template(row["template"], row["variables"], source="dec_answer@v1")
    prompt = RenderedPrompt(
        name=row["name"],
        version=row["version"],
        text=rendered,
        template=row["template"],
        variables=dict(row["variables"]),
    )
    return prompt, rendered


def _install_answer_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    assets: SceneAssets | None = None,
    runtime_error: Exception | None = None,
    outcome: Any = None,
) -> tuple[_FakeRuntime, _FakeLlmClient, RecordingLogger]:
    """替换场景运行时、模型调用面与日志出口，返回三个替身。"""
    runtime = _FakeRuntime(assets=assets, error=runtime_error)
    client = _FakeLlmClient(_response(" 模型生成的话术。 \n") if outcome is None else outcome)
    logs = RecordingLogger()
    monkeypatch.setattr(answer_module, "get_agent_runtime", lambda: runtime)
    monkeypatch.setattr(answer_module, "get_llm_client", lambda: client)
    monkeypatch.setattr(answer_module, "logger", logs)
    return runtime, client, logs


def _assert_logs_do_not_leak(logs: RecordingLogger, *extra: str) -> None:
    """断言所有日志不含消息原文、卡片文本、等待原因与其它敏感内容。"""
    forbidden = [
        SENSITIVE_MESSAGE,
        SENSITIVE_TITLE,
        SENSITIVE_DESCRIPTION,
        SENSITIVE_GAP,
        "销售部",
        "Sales",
        "上海",
        "2026-12-13",
        "iPad",
        "已发放",
        "request_id",
        "config_version",
        "facts_ref",
        "event_id",
        "progress",
        *extra,
    ]
    for line in logs.records:
        for text in forbidden:
            assert text not in line, f"日志泄露敏感内容 {text!r}：{line}"


@pytest.mark.parametrize(
    ("scene", "titles", "has_journey", "expected"),
    [
        ("HOME", ("A", "B"), True, "今天可以先办理：A、B。"),
        ("HOME", ("A", "B", "C"), True, "今天可以先办理：A、B、C。"),
        ("HOME", ("A", "B", "C", "D"), False, "今天可以先办理：A、B、C等。"),
        ("HOME", (), True, "当前暂无需要办理的任务，请稍后再来看看。"),
        ("HOME", (), False, "当前暂无进行中的旅程。"),
        ("CHAT", ("A",), True, "根据你的情况，可以先办理：A。"),
        ("CHAT", ("A", "B", "C", "D"), True, "根据你的情况，可以先办理：A、B、C等。"),
        (
            "CHAT",
            (),
            True,
            "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。",
        ),
        (
            "CHAT",
            (),
            False,
            "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。",
        ),
    ],
)
def test_fallback_answer_scene_matrix(
    scene: str,
    titles: tuple[str, ...],
    has_journey: bool,
    expected: str,
) -> None:
    """HOME 区分有 / 无旅程无卡话术，CHAT 固定对话话术，超过 3 张追加「等」。"""
    answer = fallback_answer(
        scene=scene,
        cards=[_task(title, index=index + 1) for index, title in enumerate(titles)],
        journeys=[_journey()] if has_journey else [],
    )
    assert answer == expected


@pytest.mark.parametrize(
    ("scene", "titles", "expected"),
    [
        ("HOME", ("A", "B"), "推荐任务已更新：A、B。"),
        ("CHAT", ("A",), "推荐任务已更新：A。"),
        ("HOME", ("A", "B", "C", "D"), "推荐任务已更新：A、B、C等。"),
        ("HOME", (), ""),
        ("CHAT", (), ""),
    ],
)
def test_fallback_answer_event_scene(
    scene: str,
    titles: tuple[str, ...],
    expected: str,
) -> None:
    """事件视角有卡固定「推荐任务已更新」话术，无卡返回空串。"""
    answer = fallback_answer(
        scene=scene,
        cards=[_task(title, index=index + 1) for index, title in enumerate(titles)],
        journeys=[_journey()],
        event=True,
    )
    assert answer == expected


async def test_generate_answer_builds_read_only_view_and_calls_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型成功：系统消息为渲染骨架，人类消息为只读视图 JSON，返回去空白纯文本。"""
    template = _RecordingTemplate()
    assets = _assets(template)
    runtime, client, logs = _install_answer_stubs(monkeypatch, assets=assets)
    card = _task(
        SENSITIVE_TITLE,
        index=1,
        description=SENSITIVE_DESCRIPTION,
        actions=[CardAction(code="COMPLETE_TASK", label="确认完成")],
    )
    journeys = [_journey(reason=f"入职首日必需任务尚未完成。其中「密码重置」等待{SENSITIVE_GAP}。")]

    answer = await generate_answer(
        scene="CHAT",
        cards=[card],
        journeys=journeys,
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
        selected_task_ref="t1",
    )

    assert answer == "模型生成的话术。"
    assert runtime.keys == [SCENE_DEC_ANSWER]
    assert template.render_calls == [{"language": "中文"}]
    assert client.profile_calls == [assets.profile]
    assert len(client.calls) == 1
    messages = client.calls[0]
    assert len(messages) == 2
    assert isinstance(messages[0], SystemMessage)
    assert isinstance(messages[1], HumanMessage)
    assert messages[0].content == "【渲染后的模板骨架】"

    view = json.loads(messages[1].content)
    assert set(view) == {"scene", "message", "selected_task_ref", "journeys", "cards", "gaps"}
    assert view["scene"] == "CHAT"
    assert view["message"] == SENSITIVE_MESSAGE
    assert view["selected_task_ref"] == "t1"
    assert view["gaps"] == [SENSITIVE_GAP]
    assert view["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["d1"],
            "completed": False,
            "reason": f"入职首日必需任务尚未完成。其中「密码重置」等待{SENSITIVE_GAP}。",
        }
    ]
    assert view["cards"] == [
        {
            "type": "TASK",
            "journey_instance_id": "ji1",
            "stage_id": "d1",
            "node_id": "n1",
            "task_ref": "t1",
            "title": SENSITIVE_TITLE,
            "description": SENSITIVE_DESCRIPTION,
            "reason": "已满足办理条件",
            "matched_rule_ids": ["r1"],
            "actions": [{"code": "COMPLETE_TASK", "label": "确认完成"}],
        }
    ]
    raw_view = messages[1].content
    for forbidden in (
        "progress",
        "employee",
        "department_path",
        "department_ids",
        "position",
        "region",
        "entry_date",
        "employment_status",
        "account_status",
        "devices",
        "device_ref",
        "request_id",
        "config_version",
        "facts_ref",
        "event_id",
    ):
        assert forbidden not in raw_view, f"只读视图不应包含 {forbidden}"
    assert any("source=model" in line for line in logs.records)
    assert not any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs)


async def test_generate_answer_renders_seed_skeleton_with_chinese_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """系统消息来自种子骨架按 ``{"language":"中文"}`` 重渲染的正文。"""
    prompt, expected_skeleton = _seed_prompt()
    assets = _assets(prompt)
    _, client, _ = _install_answer_stubs(monkeypatch, assets=assets)

    await generate_answer(scene="HOME", cards=[], journeys=[])

    assert client.calls[0][0].content == expected_skeleton
    assert "中文" in expected_skeleton
    assert "{{" not in expected_skeleton


async def test_generate_answer_view_keeps_home_ref_null_and_empty_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HOME 无指定任务、无等待原因时只读视图仍保留对应键（null 与空数组）。"""
    assets = _assets()
    _, client, _ = _install_answer_stubs(monkeypatch, assets=assets)

    await generate_answer(scene="HOME", cards=[], journeys=[])

    view = json.loads(client.calls[0][1].content)
    assert view == {
        "scene": "HOME",
        "message": "",
        "selected_task_ref": None,
        "journeys": [],
        "cards": [],
        "gaps": [],
    }


async def test_generate_answer_falls_back_when_scene_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景不可用：不调用模型，降级确定性模板并记录 source=fallback。"""
    runtime_error = SceneUnavailableError(msg="场景不可用", status_code=503)
    runtime, client, logs = _install_answer_stubs(
        monkeypatch,
        runtime_error=runtime_error,
        assets=_assets(),
    )

    answer = await generate_answer(
        scene="HOME",
        cards=[_task(SENSITIVE_TITLE, description=SENSITIVE_DESCRIPTION)],
        journeys=[_journey()],
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
    )

    assert answer == f"今天可以先办理：{SENSITIVE_TITLE}。"
    assert runtime.keys == [SCENE_DEC_ANSWER]
    assert client.calls == []
    assert any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs)


async def test_generate_answer_falls_back_when_template_render_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模板渲染失败：不调用模型，降级确定性模板并记录 source=fallback。"""
    _, client, logs = _install_answer_stubs(
        monkeypatch,
        assets=_assets(_FailingTemplate()),
    )

    answer = await generate_answer(
        scene="CHAT",
        cards=[_task(SENSITIVE_TITLE, description=SENSITIVE_DESCRIPTION)],
        journeys=[_journey()],
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
    )

    assert answer == f"根据你的情况，可以先办理：{SENSITIVE_TITLE}。"
    assert client.calls == []
    assert any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs, "模板渲染失败")


async def test_generate_answer_falls_back_on_model_error_without_leaking_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型异常：降级并记录来源，日志不落异常明文（可能夹带业务内容）。"""
    secret_error = "模型异常明文-不应落日志"
    _, client, logs = _install_answer_stubs(
        monkeypatch,
        assets=_assets(),
        outcome=RuntimeError(secret_error),
    )

    answer = await generate_answer(
        scene="HOME",
        cards=[_task(SENSITIVE_TITLE, description=SENSITIVE_DESCRIPTION)],
        journeys=[_journey()],
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
    )

    assert answer == f"今天可以先办理：{SENSITIVE_TITLE}。"
    assert len(client.calls) == 1
    assert any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs, secret_error)


async def _slow_model(_messages: list[Any]) -> Any:
    """慢响应替身：验证剩余预算耗尽时按超时降级。"""
    await asyncio.sleep(0.05)
    return _response("不应返回")


async def test_generate_answer_falls_back_on_model_timeout_using_remaining_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """剩余预算不足导致模型超时：降级确定性模板且不抛异常。"""
    monkeypatch.setattr(settings, "DEC_ANSWER_TIMEOUT", 30.0)
    _, client, logs = _install_answer_stubs(
        monkeypatch,
        assets=_assets(),
        outcome=_slow_model,
    )

    answer = await generate_answer(
        scene="HOME",
        cards=[_task(SENSITIVE_TITLE, description=SENSITIVE_DESCRIPTION)],
        journeys=[_journey()],
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
        remaining_budget=0.001,
    )

    assert answer == f"今天可以先办理：{SENSITIVE_TITLE}。"
    assert len(client.calls) == 1
    assert any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs)


@pytest.mark.parametrize(
    ("content", "case"),
    [
        (["多段内容"], "list"),
        (None, "none"),
        (123, "int"),
        ({"text": "x"}, "dict"),
        ("   \n\t  ", "blank"),
        ("", "empty"),
    ],
    ids=["list", "none", "int", "dict", "blank", "empty"],
)
async def test_generate_answer_falls_back_on_non_text_or_blank_content(
    monkeypatch: pytest.MonkeyPatch,
    content: Any,
    case: str,
) -> None:
    """响应不是纯文本或去空白后为空串：降级确定性模板并记录来源。"""
    _, client, logs = _install_answer_stubs(
        monkeypatch,
        assets=_assets(),
        outcome=_response(content),
    )

    answer = await generate_answer(
        scene="HOME",
        cards=[_task(SENSITIVE_TITLE, description=SENSITIVE_DESCRIPTION)],
        journeys=[_journey()],
        gaps=[SENSITIVE_GAP],
        message=SENSITIVE_MESSAGE,
    )

    assert answer == f"今天可以先办理：{SENSITIVE_TITLE}。", case
    assert len(client.calls) == 1
    assert any("source=fallback" in line for line in logs.records)
    _assert_logs_do_not_leak(logs)


async def test_generate_answer_timeout_uses_min_of_config_and_remaining_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """调用超时取配置超时与整请求剩余预算较小值；剩余预算耗尽则按 0 立即降级。"""
    timeouts: list[float] = []

    async def fake_wait_for(awaitable: Any, timeout: float) -> Any:
        """捕获传入的超时值并直接等待被包装协程。"""
        timeouts.append(timeout)
        return await awaitable

    monkeypatch.setattr(settings, "DEC_ANSWER_TIMEOUT", 30.0)
    monkeypatch.setattr(asyncio, "wait_for", fake_wait_for)
    _install_answer_stubs(monkeypatch, assets=_assets())

    await generate_answer(scene="HOME", cards=[], journeys=[], remaining_budget=4.5)
    await generate_answer(scene="HOME", cards=[], journeys=[], remaining_budget=60.0)
    await generate_answer(scene="HOME", cards=[], journeys=[], remaining_budget=None)
    await generate_answer(scene="HOME", cards=[], journeys=[], remaining_budget=-3.0)

    assert timeouts == [4.5, 30.0, 30.0, 0.0]


async def test_generate_answer_fallback_keeps_event_copy_when_chat_or_event_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """02 视角生成失败时仍按事件降级文案返回，不影响上游卡片集合。"""
    runtime_error = SceneUnavailableError(msg="场景不可用", status_code=503)
    _, _, logs = _install_answer_stubs(
        monkeypatch,
        runtime_error=runtime_error,
        assets=_assets(),
    )
    cards = [_task("A", index=1), _task("B", index=2), _task("C", index=3), _task("D", index=4)]

    answer = await generate_answer(
        scene="HOME",
        cards=cards,
        journeys=[_journey()],
        gaps=[],
        event=True,
    )

    assert answer == "推荐任务已更新：A、B、C等。"
    assert any("source=fallback" in line for line in logs.records)
