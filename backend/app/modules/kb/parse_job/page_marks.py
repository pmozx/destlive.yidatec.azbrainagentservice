"""正文页标记：把规范化页结构直接写成页码标记，不再做文本反查。

为什么按页结构直接标记：MinerU 4.x 的默认 Markdown 会隐藏页眉/页脚/页码并合并跨页块，
从正文反查版面块既会漏掉列表/表格/图片页，也会被页眉和短通用词带到文末。解析器现在
直接给出规范化分页（1 起页号 + 每页 Markdown，包含空页），标记只需按页序拼装。

口径：

1. **每页恰好一个标记**：``<<<PAGE n>>>`` 独占一行，置于该页正文之前；空页也输出标记，
   保证后续页页码不偏移。下游切片投影遇到纯标记片会丢弃正文并照常推进页码游标。
2. **标记不参与内容**：切片正文在投影前剥离标记（:func:`strip_markers`），标记既不进
   ``content``、不进向量、也不进摘要；它只活在「解析步的正文快照」里，供切片与 FAQ 读页码。
3. **没有页结构的文档不插标记**：txt / md / csv 等纯文本解析器给不出页号，调用方按
   「该文档无分页信息，页码统一记为第 1 页」告警，产物页码恒为 1。
"""

import re
from collections.abc import Sequence

from app.core.rag.parsers import ParsedPage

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


def mark_page_sections(pages: Sequence[ParsedPage]) -> str:
    """把规范化分页拼成带页标记的正文。

    Args:
        pages: 解析器提供的分页列表；每项含 1 起页号与该页 Markdown。

    Returns:
        str: 每页前插入 ``<<<PAGE n>>>`` 的正文；空页只保留标记。
    """
    sections: list[str] = []
    for page in pages:
        marker = page_marker(page.page_no)
        body = (page.markdown or "").strip()
        sections.append(f"{marker}\n{body}" if body else marker)
    return "\n\n".join(sections)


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
