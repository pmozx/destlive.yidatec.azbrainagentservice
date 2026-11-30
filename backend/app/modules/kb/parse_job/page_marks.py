"""正文页标记：把版面页码写进正文，页码不再靠文本反查。

为什么要标记而不是反查：原先 `PageLocator` 拿分片正文回版面块做逐字匹配，跨语种文档
（原文英文、答案中文改写）下重叠几乎为零，必然落空，落空后沿用上一条页码，导致整批
产物页码收敛到第 1 页。标记把「这一页从哪开始」变成正文里的事实，读页码只是数标记，
不再做任何相似度匹配。

三条口径：

1. **每页只标一次、只向前**：以 MinerU ``page_map``（块文本 + 页号）为输入，对正文做
   单调前向定位，找到该页首块就把 ``<<<PAGE n>>>`` 插在它所在行的行首；找不到就跳过
   该页并累计告警，不猜测、不复用上一页。
2. **标记不参与内容**：切片正文在投影前剥离标记（:func:`strip_markers`），标记既不进
   ``content``、不进向量、也不进摘要；它只活在「解析步的正文快照」里，供切片与 FAQ 读页码。
3. **没有版面块的文档不插标记**：txt / md / csv 等纯文本解析器给不出页号，调用方按
   「该文档无分页信息，页码统一记为第 1 页」告警，产物页码恒为 1。
"""

import re
from collections.abc import Sequence

#: 标记词形：独占一行，``<<<PAGE 12>>>``；数字是 1 起计的页号
PAGE_MARKER_TEMPLATE = "<<<PAGE {page}>>>"
PAGE_MARKER_RE = re.compile(r"<<<PAGE (\d+)>>>")
#: 整行标记（含行尾换行）：剥离时连行一起去掉，避免在正文里留一堆空行
_MARKER_LINE = re.compile(r"^[ \t]*<<<PAGE \d+>>>[ \t]*\n?", re.MULTILINE)
_BLANK_LINES = re.compile(r"\n{3,}")


def page_marker(page_no: int) -> str:
    """单页标记的文本形式（不含换行）。

    Args:
        page_no: 1 起计的页号。

    Returns:
        str: 形如 ``<<<PAGE 12>>>`` 的标记。
    """
    return PAGE_MARKER_TEMPLATE.format(page=page_no)


def mark_pages(text: str, page_map: Sequence[tuple[str, int]]) -> tuple[str, list[str]]:
    """在正文里按页插入标记，返回 ``(带标记正文, warnings)``。

    ``page_map`` 是 ``(块文本, 0 起页号)`` 的有序列表（MinerU ``content_list`` 的投影）。
    每页只看它自己的第一个块：找不到就说明这份正文与该页对不上，跳过标注比标错页更安全。

    Args:
        text: 解析器给出的正文（Markdown）。
        page_map: 版面块与页号；为空表示该文档没有分页信息。

    Returns:
        tuple[str, list[str]]: 带标记的正文与该次标注的告警（缺页清单）。
    """
    if not text or not page_map:
        return text, []
    if PAGE_MARKER_RE.search(text):
        # 已标注过（同一份正文重跑）：不重复插标记，否则标记会层层堆叠
        return text, []

    insertions: list[tuple[int, int]] = []
    missing: list[int] = []
    cursor = 0
    last_page = 0
    for block, page_idx in page_map:
        page_no = int(page_idx) + 1
        if page_no <= last_page:
            # 同一页的后续块不再参与定位：只有页首块能代表「这一页从哪开始」
            continue
        probe = str(block or "").strip()
        if not probe:
            continue
        position = text.find(probe, cursor)
        if position < 0:
            missing.append(page_no)
            last_page = page_no
            continue
        # 标记独占一行：插在该块所在行的行首，标题/段落的 Markdown 前缀留在标记之后
        line_start = text.rfind("\n", 0, position) + 1
        insertions.append((line_start, page_no))
        cursor = position
        last_page = page_no

    if not insertions:
        if missing:
            return text, [_missing_warning(missing)]
        return text, []

    pieces: list[str] = []
    previous = 0
    for line_start, page_no in insertions:
        pieces.append(text[previous:line_start])
        pieces.append(f"{page_marker(page_no)}\n")
        previous = line_start
    pieces.append(text[previous:])

    warnings: list[str] = []
    if missing:
        warnings.append(_missing_warning(missing))
    return "".join(pieces), warnings


def _missing_warning(missing: Sequence[int]) -> str:
    """缺页告警：列前 10 个页号并给总数，避免千页文档把告警撑爆。"""
    head = "、".join(str(page) for page in missing[:10])
    suffix = " 等" if len(missing) > 10 else ""
    return f"第 {head}{suffix} 页的页首块在正文中未找到，已跳过这些页的页标记（共 {len(missing)} 页）。"


def strip_markers(content: str) -> tuple[str, list[int]]:
    """剥离正文里的页标记，返回 ``(干净正文, 出现过的页号)``。

    页号按出现顺序返回：调用方先用 :func:`leading_page` 判断本片是否从页首开始，
    再用返回值做正文剥离（跨页分片按起始页归属）。

    Args:
        content: 可能含标记的正文片段。

    Returns:
        tuple[str, list[int]]: 剥离后的正文与页码序列；没有标记时页码为空列表。
    """
    pages = [int(value) for value in PAGE_MARKER_RE.findall(content or "")]
    if not pages:
        return content, []
    cleaned = _MARKER_LINE.sub("", content)
    return _BLANK_LINES.sub("\n\n", cleaned).strip(), pages


def leading_page(content: str) -> int | None:
    """分片**从页首开始**时返回该页号，否则 ``None``。

    跨页分片（页尾起头、页中又出现下一页标记）必须记起始页：片内后段的标记属于
    下一页，拿它当本片页码会把页码整体往前推一页。

    Args:
        content: 可能以页标记开头的一个分片。

    Returns:
        int | None: 首个标记的页号；分片不是从页首开始时为 ``None``。
    """
    match = PAGE_MARKER_RE.match(content.lstrip())
    return int(match.group(1)) if match else None
