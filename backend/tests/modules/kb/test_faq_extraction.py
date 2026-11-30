"""FAQ 分段抽取的纯逻辑：切段与重叠、合并去重、段级重试与续跑落点。

这些用例不需要数据库：``split_faq_segments`` / ``merge_faq_chunks`` 只吃正文，
``extract_faq`` 的模型调用被换成按页号回话的桩——验的是「切了几段、每段调没调、
失败时留下了什么」，而不是提示词内容。
"""

import pytest

from app.config.setting import settings
from app.core.agents import PURPOSE_PARSE_FAQ, build_profile
from app.core.exceptions import CustomException
from app.modules.kb.parse_job import faq_extract
from app.modules.kb.parse_job.faq_segments import (
    merge_faq_chunks,
    question_key,
    split_faq_segments,
)
from app.modules.kb.parse_job.page_marks import PAGE_MARKER_RE


def _profile():
    """FAQ 用途的模型档案；预算与超时在用例里不用，只要求能被调起来。"""
    return build_profile(PURPOSE_PARSE_FAQ, key="default", model="default")


def _page_of(text: str) -> int:
    """从片段正文里读出页标记，用来给桩回答编号。"""
    match = PAGE_MARKER_RE.search(text)
    assert match, text
    return int(match.group(1))


def _pages_of(text: str) -> tuple[int, ...]:
    """段内页标记按出现顺序去重：段覆盖哪些页只看正文里的标记。"""
    pages: list[int] = []
    for value in PAGE_MARKER_RE.findall(text):
        page = int(value)
        if page not in pages:
            pages.append(page)
    return tuple(pages)


def _row(page: int) -> dict:
    """一条最简 FAQ 切片：页码取页标记，方便断言每段各回来一条。"""
    return {
        "seq": 1,
        "heading": f"第{page}页的问题？",
        "content": "答案正文完整。",
        "source_type": "text",
        "page_from": page,
        "page_to": page,
    }


def _document(pages: int = 3, *, pad: int = 30) -> str:
    """每页一块等长正文：把预算设成一块大小，就能一段一页。"""
    return "\n".join(f"<<<PAGE {page}>>>\n第{page}页正文" + "。" * pad for page in range(1, pages + 1))


def test_split_faq_segments_overlaps_one_page_between_segments() -> None:
    """每段不超过预算，且相邻段共用一页——跨页边界的问答两边都看得到。"""
    blocks = [f"<<<PAGE {page}>>>\n" + f"第{page}页正文。" * 6 for page in range(1, 5)]
    text = "\n".join(blocks)

    segments = split_faq_segments(text, max_chars=len(blocks[0]) * 2 + 2)

    assert [_pages_of(segment.text) for segment in segments] == [(1, 2), (2, 3), (3, 4)]
    # 重叠只在段与段之间：第二段以上一段最后一页开头
    assert segments[1].text.startswith(blocks[1])
    assert [segment.index for segment in segments] == [0, 1, 2]


def test_split_faq_segments_hard_splits_an_oversized_page() -> None:
    """单页超过预算只能按行切，但每片都重复该页标记，页码归属不断。"""
    page = "<<<PAGE 7>>>\n" + "\n".join("这一行正文足够长，用来把单页撑过预算。" * 2 for _ in range(20))

    segments = split_faq_segments(page, max_chars=200)

    assert len(segments) > 1
    assert all(_pages_of(segment.text) == (7,) for segment in segments)
    assert all(segment.text.lstrip().startswith("<<<PAGE 7>>>") for segment in segments)
    # 余量只来自片间补的标记与换行，不应出现「整页塞进一段」
    assert all(len(segment.text) <= 200 + len("\n<<<PAGE 7>>>") for segment in segments)


def test_split_faq_segments_returns_nothing_for_blank_text() -> None:
    """空正文切不出段：由编排层判成请求不合法，而不是发一段空提示给模型。"""
    assert split_faq_segments("   \n  ", max_chars=1000) == []


def test_question_key_ignores_spacing_case_and_punctuation() -> None:
    """归一化只去空白/标点/下划线并忽略大小写，汉字原样保留。"""
    assert question_key("如何 申请 VPN？") == question_key("如何申请VPN?") == "如何申请vpn"
    assert question_key("   ") == ""


def test_merge_faq_chunks_keeps_first_and_renumbers() -> None:
    """段间重复的问题保留先出现的那条，合并后 seq 连续重编。"""
    first = [
        {"seq": 1, "heading": "如何申请 VPN？", "content": "答案一"},
        {"seq": 2, "heading": "密码忘了怎么办", "content": "答案二"},
    ]
    second = [
        {"seq": 1, "heading": "如何申请VPN?", "content": "答案一（重叠页带来的重复）"},
        {"seq": 2, "heading": "如何重置密码？", "content": "答案三"},
    ]

    merged, duplicates = merge_faq_chunks([first, second])

    assert [row["heading"] for row in merged] == ["如何申请 VPN？", "密码忘了怎么办", "如何重置密码？"]
    assert [row["seq"] for row in merged] == [1, 2, 3]
    assert merged[0]["content"] == "答案一"
    assert duplicates == 1


async def test_extract_faq_calls_every_segment_and_reports_progress(monkeypatch) -> None:
    """段数 ≥ 3 时全部段都参与抽取，进度按已处理段数逐段回调。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    calls: list[int] = []
    progress: list[tuple[int, int]] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        calls.append(page)
        return [_row(page)], []

    async def on_progress(done: int, total: int) -> None:
        progress.append((done, total))

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    chunks, warnings = await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=sink,
        on_progress=on_progress,
    )

    assert calls == [1, 2, 3]
    assert [row["heading"] for row in chunks] == ["第1页的问题？", "第2页的问题？", "第3页的问题？"]
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert sink.total_segments == 3 and sink.done_segments == 3
    assert any("分段抽取共 3 段" in warning for warning in warnings)


async def test_extract_faq_retries_a_failing_segment_then_raises(monkeypatch) -> None:
    """某段连续失败：整份抽取失败，但已完成段留在 sink 里供调用方写快照。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    attempts: dict[int, int] = {}

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        attempts[page] = attempts.get(page, 0) + 1
        if page == 2:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    with pytest.raises(CustomException):
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )

    assert attempts == {1: 1, 2: faq_extract.SEGMENT_ATTEMPTS}
    assert [row["heading"] for row in sink.chunks] == ["第1页的问题？"]
    assert sink.done_segments == 1


async def test_extract_faq_does_not_retry_a_truncated_segment(monkeypatch) -> None:
    """输出被截断是预算配置问题：不能在同一段上白烧 :data:`SEGMENT_ATTEMPTS` 轮。

    真实症状：模型行 max_tokens=1500 时每段都截断，三轮重试换来三次同样的失败——
    一秒没省，反而让任务多等两轮、多付两次调用。
    """
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    attempts: dict[int, int] = {}

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        attempts[page] = attempts.get(page, 0) + 1
        raise faq_extract.faq_answer.FaqOutputTruncated(msg="FAQ 提取输出被截断。", status_code=502)

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    with pytest.raises(faq_extract.faq_answer.FaqOutputTruncated):
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )

    assert attempts == {1: 1}, "截断不重试，且从第一段就直接失败"
    assert sink.chunks == [] and sink.done_segments == 0


async def test_extract_faq_resume_only_extracts_missing_segments(monkeypatch) -> None:
    """重跑带上一轮 sink 时只补缺段：已完成段不再调模型，合并后仍按序编号。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    called: list[int] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink(chunks=[_row(1)], done_segments=1)

    chunks, _ = await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=sink,
    )

    assert called == [2, 3]
    assert [row["heading"] for row in chunks] == ["第1页的问题？", "第2页的问题？", "第3页的问题？"]
    assert [row["seq"] for row in chunks] == [1, 2, 3]


async def test_extract_faq_raises_when_no_question_survives(monkeypatch) -> None:
    """各段都没抽到有效问答时整份判 502，而不是交出空切片。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        return [], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            _document(2),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=2,
            sink=faq_extract.FaqExtractionSink(),
        )
    assert "提取结果为空" in exc_info.value.msg


async def test_extract_faq_rejects_blank_document() -> None:
    """没有任何正文时不调模型：这是一次请求不合法，不是模型失败。"""
    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            "   ",
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=0,
            sink=faq_extract.FaqExtractionSink(),
        )
    assert "无有效内容" in exc_info.value.msg
