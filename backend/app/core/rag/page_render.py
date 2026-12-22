"""PDF 页图渲染与页文本提取（T2.4 / 页码回退）：把 PDF 光栅化为 PNG，供 `#02` 的 `result.pages` 与管理端按需单页预览。

为什么单独一个模块：
- 只依赖 ``pypdfium2``，与解析/分片链路解耦：MinerU 负责内容提取，这里只负责「看得见」的页图
  与（MinerU 没给版面块时的）每页文本；
- 渲染整段页与渲染单页共用 `_render_page`：两条路径产出的字节必须无区别，否则同一个对象键
  会出现两种像素口径；
- 渲染/抽取都是 CPU/内存密集的同步调用，异步链路里由调用方丢进线程池（``asyncio.to_thread``）；
- 只输出 PNG 字节或纯文本，不落盘、不拼 URL——存储与有效期由业务层决定。

PNG 编码用标准库 ``zlib`` 手写，避免为一张预览图再引入 Pillow/numpy：
pdfium 的位图默认是 BGR(A) 排列，逐行去掉 alpha 后按 RGB 写入即可。
"""

import struct
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class RenderedPage:
    """一页渲染结果：页码从 1 起，宽高为像素，``data`` 为 PNG 字节。"""

    page_no: int
    width: int
    height: int
    data: bytes


@dataclass(frozen=True)
class PdfRenderResult:
    """一次 PDF 渲染的结果与总页数（总页数只用于日志与排查，不再产生「只到前 N 页」告警）。"""

    pages: list[RenderedPage]
    total_pages: int


class PdfPageOutOfRangeError(ValueError):
    """要的页码不在文档里。

    带上总页数：调用方（管理端按需页图接口）要能说「第 51 页不存在：文档共 13 页」，
    而不是只给一个「页码越界」——用户手上并没有 PDF 本体，不知道它到底几页。
    """

    def __init__(self, page_no: int, total_pages: int) -> None:
        self.page_no = page_no
        self.total_pages = total_pages
        super().__init__(f"第 {page_no} 页不存在：文档共 {total_pages} 页。")


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    """PNG 数据块：长度 + 类型 + 内容 + CRC32。"""
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def _bitmap_to_png(bitmap) -> bytes:
    """pdfium 位图（BGR/BGRA）→ RGB PNG（无 alpha）。"""
    width = int(bitmap.width)
    height = int(bitmap.height)
    stride = int(bitmap.stride)
    channels = int(bitmap.n_channels)
    if channels not in (3, 4):
        raise ValueError(f"不支持的位图通道数：{channels}")
    pixels = bytes(bitmap.buffer)
    row_bytes = width * channels
    raw = bytearray()
    for y in range(height):
        start = y * stride
        row = pixels[start : start + row_bytes]
        rgb = bytearray(width * 3)
        # pdfium 默认 BGR(A)：R 在每像素第 3 个字节，G 第 2 个，B 第 1 个
        rgb[0::3] = row[2::channels]
        rgb[1::3] = row[1::channels]
        rgb[2::3] = row[0::channels]
        raw.append(0)  # PNG 行过滤类型：None
        raw.extend(rgb)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8bit / truecolor / 非隔行
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _png_chunk(b"IEND", b"")
    )


def _render_page(page, page_no: int, scale: float) -> RenderedPage:
    """pdfium 页对象 → PNG：预渲染与按需单页共用这一处，两条路径产出的图必须一致。"""
    bitmap = page.render(scale=scale)
    try:
        return RenderedPage(
            page_no=page_no,
            width=int(bitmap.width),
            height=int(bitmap.height),
            data=_bitmap_to_png(bitmap),
        )
    finally:
        bitmap.close()


def render_pdf_pages(data: bytes, *, max_pages: int, scale: float) -> PdfRenderResult:
    """把 PDF 前 ``max_pages`` 页渲染成 PNG（同步阻塞，调用方负责放线程池）。

    ``scale`` 是 pdfium 的缩放倍率（1.0 ≈ 72dpi，2.0 ≈ 144dpi）；``max_pages`` 以外的页不渲染，
    由调用方按需单页取（见 :func:`render_pdf_page`），不再是文档预览的能力上限。取不到的页
    不算失败：预渲染只是首屏优化。

    Args:
        data: PDF 字节。
        max_pages: 最多渲染几页（从第 1 页起）；超过实际页数时只渲染到末页。
        scale: 缩放倍率。

    Returns:
        PdfRenderResult: 页图列表与文档总页数。
    """
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(data)
    try:
        total = len(document)
        limit = max(0, min(total, max_pages))
        pages: list[RenderedPage] = []
        for index in range(limit):
            page = document[index]
            try:
                pages.append(_render_page(page, index + 1, scale))
            finally:
                page.close()
        return PdfRenderResult(pages=pages, total_pages=total)
    finally:
        document.close()


def render_pdf_page(data: bytes, page_no: int, *, scale: float) -> RenderedPage:
    """只渲染指定的一页（页码从 1 起）：管理端按需页图接口用，同步阻塞。

    与 :func:`render_pdf_pages` 共用同一页渲染与 PNG 编码实现，所以「按需补的那一页」
    与预渲染页无区别（同一个对象键、同一份像素口径）。

    Args:
        data: PDF 字节。
        page_no: 页码（从 1 起）。
        scale: 缩放倍率。

    Returns:
        RenderedPage: 该页的页码、宽高与 PNG 字节。

    Raises:
        PdfPageOutOfRangeError: 页码小于 1 或大于文档总页数。
    """
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(data)
    try:
        total = len(document)
        if page_no < 1 or page_no > total:
            raise PdfPageOutOfRangeError(page_no, total)
        page = document[page_no - 1]
        try:
            return _render_page(page, page_no, scale)
        finally:
            page.close()
    finally:
        document.close()


def extract_page_map(data: bytes) -> list[tuple[str, int]]:
    """按页抽取 PDF 文本，产出 ``(页文本, page_idx)``，供通用 RAG 的 ``PageLocator`` 兜底定位页码。

    一个页面就是一块，``PageLocator`` 靠文本前缀把分片对回页；解析任务主链路已改为
    使用解析器给出的规范化页结构直接插页标记，不再经此反查。``page_idx`` 从 0 起
    （定位器内部再 +1）。取不到文本的页（纯扫描件）跳过，不伪造页码。
    同步阻塞，调用方放线程池里跑。

    Args:
        data: PDF 文件字节。

    Returns:
        list[tuple[str, int]]: 每页 ``(压缩空白后的页文本, 0 起页索引)``；无文本页跳过。
    """
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(data)
    try:
        rows: list[tuple[str, int]] = []
        for index in range(len(document)):
            page = document[index]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range()
                finally:
                    textpage.close()
            finally:
                page.close()
            text = " ".join((text or "").split())
            if text:
                rows.append((text, index))
        return rows
    finally:
        document.close()
