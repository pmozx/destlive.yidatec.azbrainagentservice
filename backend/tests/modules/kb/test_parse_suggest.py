"""解析侧两个模型场景（``faq_answer.build_faq_chunks`` / ``pipeline.suggest_metadata``）回归。

守住四条：

1. **合成顺序**：FAQ 的 system 是「业务约束 + 骨架」，骨架来自模板发布版，pipeline 不再
   自己拼一份格式要求；
2. **模型建议只当候选**：页面已填值优先 → 模型候选 → 规则兜底，逐字段合并；
3. **输出按契约收口**：title ≤100 字、summary ≤200 字、tags 去重去空且 ≤5、``doc_type``
   枚举外丢弃（页面自己传的值不过滤——那是调用方的既有口径）；
4. **失败只降级**：超时、上游异常、非 JSON、正文为空都回落规则并写一条 warning，任务不失败。

不连数据库、不连模型：客户端是桩，档案由 ``build_profile`` 直接构造。
"""

import asyncio
import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.core.agents import ModelProfile, PURPOSE_PARSE_FAQ, PURPOSE_PARSE_SUGGESTED, build_profile
from app.modules.kb.parse_job import faq_answer, pipeline

BONE = "建议元数据骨架：只输出 JSON 对象。"


def _profile(purpose: str) -> ModelProfile:
    """一份直接构造的档案：连接方式不在本文件的关注范围内（客户端是桩）。"""
    return build_profile(purpose, key="stub-model", model="stub-model")


class _FakeModel:
    """桩模型：``outcome`` 是正文或要抛出的异常；记录收到的消息。"""

    def __init__(self, outcome: Any, *, delay: float = 0.0) -> None:
        self.outcome = outcome
        self.delay = delay
        self.seen: list[list[Any]] = []

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.seen.append(list(messages))
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return AIMessage(content=self.outcome)


class _FakeClient:
    """桩客户端：把所有档案都映射到同一个桩模型。"""

    def __init__(self, model: _FakeModel) -> None:
        self.model = model

    def chat_model(self, profile: Any, *, overrides: Any = None) -> _FakeModel:  # noqa: ANN401 - 与 LlmClient 同签名
        return self.model


def _install(
    monkeypatch: pytest.MonkeyPatch, outcome: Any, *, delay: float = 0.0, module: Any = pipeline
) -> _FakeModel:
    """装上桩客户端并返回桩模型（断言它收没收到请求、看到的是什么）。

    桩打在「被调函数所在模块」上：FAQ 抽取已搬到 :mod:`faq_answer`，只有建议元数据还在 pipeline。
    """
    model = _FakeModel(outcome, delay=delay)
    monkeypatch.setattr(module, "get_llm_client", lambda: _FakeClient(model))
    return model


async def test_faq_system_composes_business_then_bone(monkeypatch: pytest.MonkeyPatch) -> None:
    """FAQ 的 system 必须是「契约业务约束 + 模板骨架」，回归正文才进 human。"""
    model = _install(
        monkeypatch,
        '[{"question": "怎么开通？", "answer": "在服务台提交申请，由负责人开通。"}]',
        module=faq_answer,
    )

    await faq_answer.build_faq_chunks(
        "正文",
        prompt_text="业务约束：只依据原文。",
        bone="骨架：输出 JSON 数组。",
        profile=_profile(PURPOSE_PARSE_FAQ),
        language="zh-CN",
        page_count=0,
    )

    system = model.seen[0][0].content
    assert system == "业务约束：只依据原文。\n\n骨架：输出 JSON 数组。"
    assert "zh-CN" in model.seen[0][1].content


async def test_model_values_are_trimmed_and_deduplicated(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型给的值按契约收口：超长截断、tags 去重去空且最多 5 个。"""
    payload = json.dumps(
        {"title": "标" * 150, "summary": "摘" * 300, "tags": ["VPN", "VPN", " ", "a", "b", "c", "d"], "doc_type": "FAQ"},
        ensure_ascii=False,
    )
    _install(monkeypatch, payload)

    suggested, doc_type, warnings = await pipeline.suggest_metadata(
        {}, "正文", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert len(suggested["title"]) == 100
    assert len(suggested["summary"]) == 200
    assert suggested["tags"] == ["VPN", "a", "b", "c", "d"]
    assert doc_type == "FAQ"
    assert warnings == []


async def test_page_values_win_over_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """页面已填值优先；页面没填 doc_type 时才用模型的。"""
    _install(monkeypatch, '{"title": "模型标题", "summary": "模型摘要", "tags": ["模型标签"], "doc_type": "FAQ"}')

    suggested, doc_type, _ = await pipeline.suggest_metadata(
        {"title": "页面标题", "summary": "页面摘要", "tags": ["页面标签"]},
        "正文",
        "guide.md",
        bone=BONE,
        profile=_profile(PURPOSE_PARSE_SUGGESTED),
    )

    assert suggested == {"title": "页面标题", "summary": "页面摘要", "tags": ["页面标签"]}
    assert doc_type == "FAQ"


async def test_complete_page_metadata_skips_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """页面四个字段都填齐就不必调模型：页面值本来就是最终口径。"""
    model = _install(monkeypatch, '{"title": "不该被用到"}')

    suggested, doc_type, warnings = await pipeline.suggest_metadata(
        {"title": "T", "summary": "S", "tags": ["a"], "doc_type": "SOP"},
        "正文",
        "guide.md",
        bone=BONE,
        profile=_profile(PURPOSE_PARSE_SUGGESTED),
    )

    assert model.seen == [], "字段填齐时不该再发一次模型请求"
    assert suggested == {"title": "T", "summary": "S", "tags": ["a"]}
    assert doc_type == "SOP", "页面自己传的 doc_type 不做枚举过滤"
    assert warnings == []


async def test_doc_type_outside_the_enum_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型给枚举外的类别就丢掉，不自造一个写进产物。"""
    _install(monkeypatch, '{"title": "标题", "doc_type": "SOP"}')

    suggested, doc_type, _ = await pipeline.suggest_metadata(
        {}, "正文", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert suggested["title"] == "标题"
    assert "doc_type" not in suggested
    assert doc_type is None


async def test_invalid_json_falls_back_to_rules_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 JSON 输出回落规则推导，并留一条可读 warning（任务仍成功）。"""
    _install(monkeypatch, "抱歉，我无法给出结构化结果。")

    suggested, doc_type, warnings = await pipeline.suggest_metadata(
        {}, "# 正文标题\n\n正文内容", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert suggested["title"] == "正文标题", "规则版从首个标题行兜底"
    assert doc_type is None
    assert warnings == ["AI 建议元数据生成失败，已按规则推导。"]


async def test_timeout_falls_back_to_rules_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """超时同样只降级：档案预算在构造期取配置，所以 patch 之后才能建档案。"""
    _install(monkeypatch, '{"title": "标题"}', delay=1.0)
    monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_TIMEOUT", 0.05)

    suggested, _, warnings = await pipeline.suggest_metadata(
        {}, "正文", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert warnings == ["AI 建议元数据生成失败，已按规则推导。"]


async def test_upstream_error_falls_back_to_rules_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游异常不穿透：建议元数据是起草稿，不能拖垮整份解析。"""
    _install(monkeypatch, RuntimeError("模型服务 502"))

    suggested, _, warnings = await pipeline.suggest_metadata(
        {}, "正文", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert warnings == ["AI 建议元数据生成失败，已按规则推导。"]


async def test_empty_text_skips_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """正文为空时不发请求（模型只会编），直接按文件名规则推导。"""
    model = _install(monkeypatch, '{"title": "模型标题"}')

    suggested, _, warnings = await pipeline.suggest_metadata(
        {}, "   ", "vpn-guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert model.seen == []
    assert suggested is not None
    assert suggested["title"] == "vpn-guide"
    assert warnings == ["文档正文为空，建议元数据按规则推导。"]


async def test_long_text_is_truncated_with_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """正文超过预算时截断后再送模型，并写一条 warning（否则「为什么后半段没生效」无从解释）。"""
    monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_MAX_CHARS", 5)
    model = _install(monkeypatch, '{"title": "标题"}')

    _, _, warnings = await pipeline.suggest_metadata(
        {}, "0123456789", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert "01234" in model.seen[0][1].content
    assert "56789" not in model.seen[0][1].content
    assert any("仅使用前 5 字符" in item for item in warnings)
