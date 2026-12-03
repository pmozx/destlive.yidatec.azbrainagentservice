"""解析侧两个模型场景（``faq_answer.build_faq_chunks`` / ``pipeline.suggest_metadata``）回归。

守住四条：

1. **合成顺序**：FAQ 的 system 是「业务约束 + 骨架」，骨架来自模板发布版，pipeline 不再
   自己拼一份格式要求；
2. **模型建议只当候选**：页面已填值优先 → 模型候选 → 规则兜底，逐字段合并；
3. **输出按契约收口**：title ≤100 字、summary ≤200 字、tags 去重去空且 ≤5、``doc_type``
   枚举外丢弃（页面自己传的值不过滤——那是调用方的既有口径）；
4. **失败只降级**：超时、上游异常、非 JSON、正文为空都回落规则并写一条 warning，任务不失败；
5. **长文档按结构采样**：送模型的正文在预算内覆盖头/中/尾的标题与首段，不产生用户告警，
   页标记既不进模型也不进兜底标题/摘要。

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


def _long_document(sections: int = 24) -> str:
    """带页标记、标题、首段与长正文的文档：首、中、尾都有可辨识的标题。"""
    return "\n\n".join(
        f"<<<PAGE {index}>>>\n\n## 第{index}节\n\n第{index}节的开篇段落。\n\n第{index}节的补充段落。" + "中段正文很长。" * 12
        for index in range(1, sections + 1)
    )


def _sent_body(model: _FakeModel) -> str:
    """从桩模型收到的 human 消息里取「文档正文：」之后的部分（采样结果就在里面）。"""
    return model.seen[0][1].content.split("文档正文：\n", 1)[1]


async def test_long_document_is_sampled_across_the_whole_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """采样覆盖头/中/尾的标题与各节首段，且不再回「仅使用前 N 字符」告警。

    旧的「只取前 6000 字」让 300 页文档的元数据只描述开头，中后段对模型完全不可见。
    """
    monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_SAMPLE_CHARS", 1200)
    model = _install(monkeypatch, '{"title": "标题"}')

    _, _, warnings = await pipeline.suggest_metadata(
        {}, _long_document(), "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    body = _sent_body(model)
    assert "## 第1节" in body
    assert "## 第12节" in body, "中段标题也要在，否则元数据只描述了开头"
    assert "## 第24节" in body, "结尾标题也要在"
    assert "第1节的开篇段落" in body and "第24节的开篇段落" in body
    assert "<<<PAGE" not in body
    assert warnings == [], "采样是内部行为，不该占住用户的告警列表"


async def test_a_tighter_budget_fills_the_ends_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """预算调小：开头与结尾先满足，中段让位，总长不超预算。"""
    monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_SAMPLE_CHARS", 300)
    model = _install(monkeypatch, '{"title": "标题"}')

    await pipeline.suggest_metadata(
        {}, _long_document(), "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    body = _sent_body(model)
    assert len(body) <= 300
    assert "## 第1节" in body and "## 第24节" in body
    assert "## 第12节" not in body


async def test_sampling_budget_is_configurable_and_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    """预算可配：调小后送入文本相应变短；原长与采样长只进日志。"""
    logged: list[str] = []
    monkeypatch.setattr(pipeline.logger, "info", lambda msg, *args: logged.append(msg.format(*args)))

    lengths: dict[int, int] = {}
    for budget in (300, 1500):
        monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_SAMPLE_CHARS", budget)
        model = _install(monkeypatch, '{"title": "标题"}')
        await pipeline.suggest_metadata(
            {}, _long_document(), "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
        )
        lengths[budget] = len(_sent_body(model))

    assert lengths[300] < lengths[1500] <= 1500
    assert any("原长=" in line and "采样后=" in line for line in logged)


async def test_short_document_is_only_stripped_not_sampled(monkeypatch: pytest.MonkeyPatch) -> None:
    """没超预算的文档不丢正文，但仍剔页标记（模型输入不该看见内部记号）。"""
    monkeypatch.setattr(pipeline.settings, "PARSE_SUGGEST_SAMPLE_CHARS", 6000)
    model = _install(monkeypatch, '{"title": "标题"}')

    await pipeline.suggest_metadata(
        {}, "<<<PAGE 1>>>\n\n# 手册\n\n这段正文很短。", "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    body = _sent_body(model)
    assert "这段正文很短。" in body
    assert "<<<PAGE" not in body


async def test_fallback_title_and_summary_drop_page_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型失败回落规则时，建议标题与摘要里也不该出现 ``<<<PAGE n>>>``。"""
    _install(monkeypatch, RuntimeError("模型服务不可用"))
    text = "<<<PAGE 1>>>\n\n# 账号归还流程\n\n<<<PAGE 2>>>\n\n员工离职前需归还账号。" + "补充说明。" * 30

    suggested, _, warnings = await pipeline.suggest_metadata(
        {}, text, "guide.md", bone=BONE, profile=_profile(PURPOSE_PARSE_SUGGESTED)
    )

    assert suggested is not None
    assert suggested["title"] == "账号归还流程"
    assert "<<<PAGE" not in suggested["summary"]
    assert warnings == ["AI 建议元数据生成失败，已按规则推导。"]
