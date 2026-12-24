"""FAQ 分段抽取的纯逻辑：切段与重叠、合并去重、段级重试与续跑落点。

这些用例不需要数据库：``split_faq_segments`` / ``merge_faq_chunks`` 只吃正文，
``extract_faq`` 的模型调用被换成按页号回话的桩——验的是「切了几段、每段调没调、
失败时留下了什么」，而不是提示词内容。
"""

import asyncio
import time

import pytest

from app.config.setting import settings
from app.core.agents import PURPOSE_PARSE_FAQ, build_profile
from app.core.exceptions import CustomException
from app.core.logger import logger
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


def test_sink_snapshot_round_trips_segment_layout() -> None:
    """新形状快照往返一致：段号集合、按段切片、告警与总段数都原样带回。"""
    sink = faq_extract.FaqExtractionSink(total_segments=3)
    sink.mark_done(2, [_row(3)], ["第 3 段告警"])
    sink.mark_done(0, [_row(1)], [])

    restored = faq_extract.FaqExtractionSink.from_snapshot(sink.snapshot())

    assert restored.done_indexes == {0, 2}
    assert restored.total_segments == 3
    assert [row["heading"] for row in restored.chunks] == ["第1页的问题？", "第3页的问题？"]
    assert restored.warnings == ["第 3 段告警"]
    assert restored.snapshot() == sink.snapshot()


def test_sink_reads_legacy_prefix_snapshot_in_chunk_order() -> None:
    """旧形状只有「连续完成了几段」：按段号 0..n-1 完成恢复，切片顺序不变。"""
    legacy = {
        "chunks": [_row(1), _row(2)],
        "warnings": ["上一轮的告警"],
        "done_segments": 2,
    }

    sink = faq_extract.FaqExtractionSink.from_snapshot(legacy)

    assert sink.done_indexes == {0, 1}
    assert [row["heading"] for row in sink.chunks] == ["第1页的问题？", "第2页的问题？"]
    assert sink.warnings == ["上一轮的告警"]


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


def test_merge_faq_chunks_sorts_merged_rows_by_page() -> None:
    """合并后的产物按页升序，seq 从 1 连续重排。

    真实症状（UAT FAQ 任务 ea0779b7）：61 条切片的 page_from 是 ``[11, 1, 11, 16, 15, ...]``，
    页码合法（1..64）但顺序乱：seq 记的是「哪段先完成」而不是「第几页」。
    """
    batch_a = [
        {"seq": 1, "heading": "第11页的问题？", "content": "答案甲", "page_from": 11, "page_to": 11},
        {"seq": 2, "heading": "第1页的问题？", "content": "答案乙", "page_from": 1, "page_to": 1},
    ]
    batch_b = [
        {"seq": 1, "heading": "第16页的问题？", "content": "答案丙", "page_from": 16, "page_to": 16},
    ]

    merged, duplicates = merge_faq_chunks([batch_a, batch_b])

    assert duplicates == 0
    assert [row["page_from"] for row in merged] == [1, 11, 16]
    assert [row["seq"] for row in merged] == [1, 2, 3]
    # 排序只挪位置：正文与页码原样保留
    assert [row["content"] for row in merged] == ["答案乙", "答案甲", "答案丙"]
    assert [row["page_to"] for row in merged] == [1, 11, 16]


def test_merge_faq_chunks_is_stable_within_one_page() -> None:
    """同一页的多条 FAQ 保持原有相对顺序：排序不打断问答簇。"""
    batch = [
        {"seq": 1, "heading": "同页第二问？", "content": "答案二", "page_from": 5, "page_to": 5},
        {"seq": 2, "heading": "前一页的问题？", "content": "答案一", "page_from": 3, "page_to": 3},
        {"seq": 3, "heading": "同页第三问？", "content": "答案三", "page_from": 5, "page_to": 5},
    ]

    merged, _ = merge_faq_chunks([batch])

    assert [(row["page_from"], row["heading"]) for row in merged] == [
        (3, "前一页的问题？"),
        (5, "同页第二问？"),
        (5, "同页第三问？"),
    ]
    assert [row["seq"] for row in merged] == [1, 2, 3]


def test_merge_faq_chunks_deduplicates_before_sorting() -> None:
    """先去重再排序：重叠页带来的重复仍留首次出现的正文，重复计数不变。"""
    first = [
        {"seq": 1, "heading": "如何申请 VPN？", "content": "答案一（首次出现）", "page_from": 12, "page_to": 12},
        {"seq": 2, "heading": "密码忘了怎么办？", "content": "答案二", "page_from": 3, "page_to": 3},
    ]
    second = [
        {"seq": 1, "heading": "如何申请VPN?", "content": "答案一（重叠页复述）", "page_from": 12, "page_to": 12},
        {"seq": 2, "heading": "如何重置密码？", "content": "答案三", "page_from": 7, "page_to": 7},
    ]

    merged, duplicates = merge_faq_chunks([first, second])

    assert duplicates == 1
    assert [row["page_from"] for row in merged] == [3, 7, 12]
    assert [row["content"] for row in merged] == ["答案二", "答案三", "答案一（首次出现）"]
    assert [row["seq"] for row in merged] == [1, 2, 3]


def test_merge_faq_chunks_puts_pageless_rows_last() -> None:
    """没有页码的条目集中排在最后，而不是混在中间。"""
    batch = [
        {"seq": 1, "heading": "没有页码字段？", "content": "答案甲"},
        {"seq": 2, "heading": "第9页的问题？", "content": "答案乙", "page_from": 9, "page_to": 9},
        {"seq": 3, "heading": "页码为空？", "content": "答案丙", "page_from": None, "page_to": None},
        {"seq": 4, "heading": "第2页的问题？", "content": "答案丁", "page_from": 2, "page_to": 2},
    ]

    merged, _ = merge_faq_chunks([batch])

    assert [(row.get("page_from"), row["heading"]) for row in merged] == [
        (2, "第2页的问题？"),
        (9, "第9页的问题？"),
        (None, "没有页码字段？"),
        (None, "页码为空？"),
    ]
    assert [row["seq"] for row in merged] == [1, 2, 3, 4]


def test_merge_faq_chunks_is_repeatable() -> None:
    """排序是纯合并期变换：同一输入合并两次结果逐字一致，重跑不漂移。"""
    batches = [
        [
            {"seq": 1, "heading": "第11页的问题？", "content": "答案甲", "page_from": 11, "page_to": 11},
            {"seq": 2, "heading": "第1页的问题？", "content": "答案乙", "page_from": 1, "page_to": 1},
        ],
        [{"seq": 1, "heading": "没有页码？", "content": "答案丙"}],
    ]

    assert merge_faq_chunks(batches) == merge_faq_chunks(batches)


async def test_extract_faq_calls_every_segment_and_reports_progress(monkeypatch) -> None:
    """段数 ≥ 3 时全部段都参与抽取，进度按已处理段数逐段回调。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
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
    assert sink.total_segments == 3 and sink.done_indexes == {0, 1, 2}
    assert any("分段抽取共 3 段" in warning for warning in warnings)


async def test_extract_faq_limits_in_flight_calls_to_the_configured_concurrency(monkeypatch) -> None:
    """最大同时在飞调用数等于配置值：并发只改调度，不越过闸门。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 2)
    in_flight = 0
    peak = 0

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        nonlocal in_flight, peak
        page = _page_of(text)
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    chunks, _ = await faq_extract.extract_faq(
        _document(4),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=4,
        sink=faq_extract.FaqExtractionSink(),
    )

    assert peak == 2
    assert [row["heading"] for row in chunks] == [f"第{page}页的问题？" for page in (1, 2, 3, 4)]


async def test_extract_faq_with_concurrency_one_stays_strictly_serial(monkeypatch) -> None:
    """并发设 1 即回退串行：同一时刻只有一个在飞调用，调用顺序与段号一致。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    called: list[int] = []
    in_flight = 0
    peak = 0

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        nonlocal in_flight, peak
        page = _page_of(text)
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        called.append(page)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=faq_extract.FaqExtractionSink(),
    )

    assert peak == 1
    assert called == [1, 2, 3]


async def test_extract_faq_merges_by_segment_index_when_calls_finish_out_of_order(monkeypatch) -> None:
    """桩让后段先回：切片与告警仍按段号升序，seq 连续，进度只增不减。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 3)
    delays = {1: 0.03, 2: 0.02, 3: 0.01}
    progress: list[int] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        await asyncio.sleep(delays[page])
        return [_row(page)], [f"第{page}段告警"]

    async def on_progress(done: int, total: int) -> None:
        progress.append(done)

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    chunks, warnings = await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=faq_extract.FaqExtractionSink(),
        on_progress=on_progress,
    )

    assert [row["heading"] for row in chunks] == ["第1页的问题？", "第2页的问题？", "第3页的问题？"]
    assert [row["seq"] for row in chunks] == [1, 2, 3]
    assert progress == sorted(progress) and progress[-1] == 3
    assert warnings[:3] == ["第1段告警", "第2段告警", "第3段告警"]


async def test_extract_faq_orders_chunks_by_page_but_not_warnings(monkeypatch) -> None:
    """模型在段里先答后面的页、再答前面的页：产物按页升序，告警仍按段号顺序。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 3)
    # 段与页错位：第 1 段抽到的是后面的页，第 3 段抽到的是前面的页
    reported = {1: 3, 2: 1, 3: 2}

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        return [_row(reported[page])], [f"第{page}段告警"]

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    chunks, warnings = await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=faq_extract.FaqExtractionSink(),
    )

    assert [row["page_from"] for row in chunks] == [1, 2, 3]
    assert [row["seq"] for row in chunks] == [1, 2, 3]
    # 告警是排障信息，不参与排序
    assert warnings[:3] == ["第1段告警", "第2段告警", "第3段告警"]


async def test_extract_faq_names_the_failed_segment_under_concurrency(monkeypatch) -> None:
    """并发下也要说清第几段失败：整任务失败，已完成段留在 sink 里续跑。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 3)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0)

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        if page == 2:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )

    assert "第 2/共 3 段失败（第 2 页），请稍后重试或联系管理员。" == exc_info.value.msg
    assert "上游抖动" not in exc_info.value.msg, "内部异常文本不能带给调用方"
    assert 0 in sink.done_indexes, "先完成的段不能被取消带走"


async def test_failed_segment_message_includes_page_range(monkeypatch) -> None:
    """失败位置要能落到页码：跨页段报「第 2-3 页」，且不泄漏原始异常。"""
    blocks = [f"<<<PAGE {page}>>>\n" + f"第{page}页正文。" * 6 for page in range(1, 5)]
    text = "\n".join(blocks)
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", len(blocks[0]) * 2 + 2)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0)

    async def fake_build(chunk: str, **_kwargs) -> tuple[list[dict], list[str]]:
        if _pages_of(chunk) == (2, 3):
            raise CustomException(msg="上游报错 deepseek max_tokens=4096", status_code=502)
        return [_row(_page_of(chunk))], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            text,
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=4,
            sink=faq_extract.FaqExtractionSink(),
        )

    assert exc_info.value.msg == "第 2/共 3 段失败（第 2-3 页），请稍后重试或联系管理员。"
    assert "deepseek" not in exc_info.value.msg
    assert "max_tokens" not in exc_info.value.msg


async def test_extract_faq_backs_off_between_retryable_attempts(monkeypatch) -> None:
    """可重试错误之间要退避：不让抖动在瞬间把上游再打三遍。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0.05)
    stamps: list[float] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        stamps.append(time.monotonic())
        if page == 1:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    with pytest.raises(CustomException):
        await faq_extract.extract_faq(
            _document(2),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=2,
            sink=faq_extract.FaqExtractionSink(),
        )

    assert len(stamps) == faq_extract.SEGMENT_ATTEMPTS
    assert stamps[1] - stamps[0] >= 0.05
    assert stamps[2] - stamps[1] >= 0.1, "退避翻倍"


async def test_extract_faq_empty_result_is_the_same_502_under_concurrency(monkeypatch) -> None:
    """并发下各段都为空仍判 502，文案与串行版逐字相同。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 3)

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        return [], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)

    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=faq_extract.FaqExtractionSink(),
        )
    assert exc_info.value.msg == "FAQ 提取结果为空：未找到有效的问题与答案。"
    assert exc_info.value.status_code == 502


async def test_extract_faq_retries_a_failing_segment_then_raises(monkeypatch) -> None:
    """某段连续失败：整份抽取失败，但已完成段留在 sink 里供调用方写快照。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0)
    attempts: dict[int, int] = {}

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        attempts[page] = attempts.get(page, 0) + 1
        if page == 2:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    with pytest.raises(CustomException) as exc_info:
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )

    assert "第 2/共 3 段失败" in exc_info.value.msg
    assert "上游抖动" not in exc_info.value.msg
    assert attempts == {1: 1, 2: faq_extract.SEGMENT_ATTEMPTS}
    assert [row["heading"] for row in sink.chunks] == ["第1页的问题？"]
    assert sink.done_indexes == {0}


async def test_extract_faq_does_not_retry_a_truncated_segment(monkeypatch) -> None:
    """输出被截断是预算配置问题：不能在同一段上白烧 :data:`SEGMENT_ATTEMPTS` 轮。

    真实症状：模型行 max_tokens=1500 时每段都截断，三轮重试换来三次同样的失败——
    一秒没省，反而让任务多等两轮、多付两次调用。
    """
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    attempts: dict[int, int] = {}

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        attempts[page] = attempts.get(page, 0) + 1
        raise faq_extract.faq_answer.FaqOutputTruncated(
            msg="FAQ 提取输出被截断：parse-faq 引用的模型行 deepseek-v4-flash 的 max_tokens=4096",
            status_code=502,
        )

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink()

    with pytest.raises(faq_extract.faq_answer.FaqOutputTruncated) as exc_info:
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )

    assert exc_info.value.msg == "第 1/共 3 段失败（第 1 页），请稍后重试或联系管理员。"
    assert "deepseek" not in exc_info.value.msg and "max_tokens" not in exc_info.value.msg
    assert attempts == {1: 1}, "截断不重试，且从第一段就直接失败"
    assert sink.chunks == [] and sink.done_indexes == set()


async def test_extract_faq_resume_only_extracts_missing_segments(monkeypatch) -> None:
    """重跑带上一轮 sink 时只补缺段：已完成段不再调模型，合并后仍按序编号。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    called: list[int] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink.from_snapshot(
        {
            "segments": [{"index": 0, "chunks": [_row(1)], "warnings": []}],
            "done_indexes": [0],
            "total_segments": 3,
        }
    )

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


async def test_extract_faq_keeps_a_segment_with_no_faq_as_done(monkeypatch) -> None:
    """某段确实没有问答也算完成：切片为空不能让它被当成「没做过」再调一遍。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    called: list[int] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink.from_snapshot(
        {
            "segments": [
                {"index": 0, "chunks": [_row(1)], "warnings": []},
                {"index": 1, "chunks": [], "warnings": ["第 2 段没有可用问答"]},
            ],
            "done_indexes": [0, 1],
            "total_segments": 3,
        }
    )

    chunks, warnings = await faq_extract.extract_faq(
        _document(3),
        prompt_text="提取 FAQ",
        bone="FAQ 骨架",
        profile=_profile(),
        language="zh-CN",
        page_count=3,
        sink=sink,
    )

    assert called == [3]
    assert [row["heading"] for row in chunks] == ["第1页的问题？", "第3页的问题？"]
    assert "第 2 段没有可用问答" in warnings


async def test_extract_faq_drops_out_of_range_resume_indexes(monkeypatch) -> None:
    """分段规则变化后旧段号越界：丢弃并在日志里写明数量，缺的段仍然要补。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    called: list[int] = []

    async def fake_build(text: str, **_kwargs) -> tuple[list[dict], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    sink = faq_extract.FaqExtractionSink.from_snapshot(
        {
            "segments": [
                {"index": 0, "chunks": [_row(1)], "warnings": []},
                {"index": 5, "chunks": [_row(9)], "warnings": []},
            ],
            "done_indexes": [0, 5],
            "total_segments": 6,
        }
    )
    messages: list[str] = []
    handler = logger.add(messages.append, level="WARNING")
    try:
        await faq_extract.extract_faq(
            _document(3),
            prompt_text="提取 FAQ",
            bone="FAQ 骨架",
            profile=_profile(),
            language="zh-CN",
            page_count=3,
            sink=sink,
        )
    finally:
        logger.remove(handler)

    assert called == [2, 3]
    assert sink.done_indexes == {0, 1, 2}
    assert any("丢弃" in message and "1" in message for message in messages)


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
