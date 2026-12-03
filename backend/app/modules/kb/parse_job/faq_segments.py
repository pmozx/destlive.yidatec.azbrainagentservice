"""FAQ 分段与合并：按页边界把长文档切成模型吃得下的若干段，段间重叠 1 页。

为什么不再截断：UAT 实测约 62,600 字符的文档只喂进去 48%，一半内容没参与抽取。截断
等于静默丢内容，与「全覆盖」的要求冲突；分段是唯一能既守住单次输入预算、又不丢内容的
做法。

两条边界：

1. **不切断页**：页是页码归属的最小单位，切在页中间会让模型回报的页码对不上原文。
   单页本身超过预算时只能按字符切，但每片都重复该页的标记，页码仍然成立。
2. **重叠 1 页**：跨页边界的问答（问题在上一页、答案在下一页）两边都要能看到，
   否则切段会把这类问答切丢。重叠只发生在段与段之间，段内不重复。

合并按「问题归一化后完全相等」判重：去空白与标点、忽略大小写，近义重复不做——
阈值放宽会把两个确实不同的问题合并掉，那比多一条重复更难发现。

去重后再按页**稳定排序**并重排 ``seq``：分段是并发跑的，「合并顺序」只反映段号与模型
在一段里的输出顺序，不反映文档顺序（UAT FAQ 任务实测出 ``page_from`` 为
``[11, 1, 11, 16, 15, ...]``）。``seq`` 对调用方一直是展示顺序，按页排才读得通：无页码的
排最后、同页保持原有相对顺序。排序会改变 ``seq`` 的取值，而发布侧条目哈希含 ``seq``，
因此**未来**发布的 FAQ 条目哈希会与旧版不同；已发布条目不重算、不回填。重复计数与逐段
告警不参与排序——那是排障信息，不是产物。
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .page_marks import PAGE_MARKER_RE, page_marker

#: 在页标记处切开（前视保留标记本身）：每块 = 一页的标记 + 该页正文
_PAGE_SPLIT = re.compile(r"(?=[ \t]*<<<PAGE \d+>>>)", re.MULTILINE)
#: 问题归一化：空白、标点、下划线一律去掉；中文汉字在 ``\w`` 内，不会被误删
_NOISE = re.compile(r"[\s\W_]+", re.UNICODE)
_PIECE_SEPARATOR = "\n"


@dataclass(frozen=True)
class FaqSegment:
    """一段待抽取的正文（页码是全局的，就在正文的页标记里，不另行记录）。"""

    index: int
    text: str


def split_faq_segments(text: str, *, max_chars: int) -> list[FaqSegment]:
    """按页边界切段，每段不超过 ``max_chars``，段间重叠 1 页。

    Args:
        text: 带页标记的正文（extract 步的产物）。
        max_chars: 单段字符预算，通常取 ``PARSE_FAQ_MAX_CHARS``。

    Returns:
        list[FaqSegment]: 有序分段；空正文返回空列表。
    """
    body = (text or "").strip()
    if not body:
        return []
    budget = max(1, int(max_chars))
    blocks = [piece for block in _page_blocks(body) for piece in _fit_page(block, budget)]

    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for block in blocks:
        if current and size + len(block) > budget:
            groups.append(current)
            # 重叠 1 页：新段以刚收尾的最后一页开头；放不下就放弃重叠（段本身仍完整）
            tail = current[-1]
            current = [tail] if len(tail) + len(block) <= budget else []
            size = sum(len(item) for item in current)
        current.append(block)
        size += len(block)
    if current:
        groups.append(current)

    return [
        FaqSegment(index=index, text=_PIECE_SEPARATOR.join(items))
        for index, items in enumerate(groups)
    ]


def question_key(text: str) -> str:
    """问题归一化键：去空白与标点、忽略大小写；完全相等即视为重复。

    Args:
        text: 问题标题原文。

    Returns:
        str: 归一化后的比较键；空问题返回空串。
    """
    return _NOISE.sub("", (text or "").lower())


def merge_faq_chunks(
    batches: Iterable[Sequence[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], int]:
    """按问题归一化键去重，再按页稳定排序，最后从 1 重编 ``seq``。

    先去重再排序：去重口径是「保留首次出现」，靠的是原始抽到顺序，不能被排序打乱。
    排序只挤位置：``heading``、``content``、``page_from`` / ``page_to`` 原样保留。

    Args:
        batches: 按抽取顺序排列的切片批次（每段一批）。

    Returns:
        tuple[list[dict[str, Any]], int]: 按页排好的切片与被去掉的重复条数。
    """
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    duplicates = 0
    for batch in batches:
        for row in batch:
            key = question_key(str(row.get("heading") or row.get("content") or ""))
            if key and key in seen:
                duplicates += 1
                continue
            if key:
                seen.add(key)
            merged.append(dict(row))
    merged.sort(key=_page_order_key)
    for index, item in enumerate(merged, start=1):
        item["seq"] = index
    return merged, duplicates


def _page_order_key(row: dict[str, Any]) -> tuple[int, int]:
    """排序键：有页码的在前、页码升序。``list.sort`` 稳，同页因此保持原有相对顺序。"""
    try:
        page = int(row.get("page_from"))
    except (TypeError, ValueError):
        return (1, 0)
    return (0, page) if page > 0 else (1, 0)


def _page_blocks(text: str) -> list[str]:
    """按页标记切块：第一块是首个标记之前的头部（可能为空）。"""
    return [block.strip("\n") for block in _PAGE_SPLIT.split(text) if block.strip()]


def _fit_page(block: str, budget: int) -> list[str]:
    """单页超预算时按行边界硬切，每片重复该页标记；不超预算原样返回。"""
    if len(block) <= budget:
        return [block]
    marker = PAGE_MARKER_RE.search(block)
    label = f"{page_marker(int(marker.group(1)))}\n" if marker else ""
    pieces: list[str] = []
    rest = block
    while rest:
        room = max(1, budget - (len(label) if pieces else 0))
        cut = _cut_after_line(rest, room)
        piece = rest[:cut]
        rest = rest[cut:]
        # 首片自带页标记，后续片补一个，页码归属才不断
        pieces.append(f"{label}{piece}" if pieces and label else piece)
    return pieces


def _cut_after_line(text: str, room: int) -> int:
    """切点：能在预算内贴近行首就切在行首，避免把一句话从中间劈成两段。"""
    if len(text) <= room:
        return len(text)
    edge = text.rfind("\n", 0, room + 1)
    return edge + 1 if edge >= room // 2 else room
