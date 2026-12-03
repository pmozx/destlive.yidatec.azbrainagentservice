"""PDF 页图渲染与页文本提取（T2.4 / 页码回退）：把 PDF 逐页光栅化为 PNG，供 `#02` 的 `result.pages` 预览。

为什么单独一个模块：
- 只依赖 ``pypdfium2``，与解析/分片链路解耦：MinerU 负责内容提取，这里只负责「看得见」的页图
  与（MinerU 没给版面块时的）每页文本；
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
                bitmap = page.render(scale=scale)
                try:
                    pages.append(
                        RenderedPage(
                            page_no=index + 1,
                            width=int(bitmap.width),
                            height=int(bitmap.height),
                            data=_bitmap_to_png(bitmap),
                        )
                    )
                finally:
                    bitmap.close()
            finally:
                page.close()
        return PdfRenderResult(pages=pages, total_pages=total)
    finally:
        document.close()


def extract_page_map(data: bytes) -> list[tuple[str, int]]:
    """按页抽取 PDF 文本，产出与 MinerU ``content_list`` 同口径的 ``(页文本, page_idx)``。

    MinerU 只有精准解析才回版面块；flash 模式下 ``page_map`` 为空，分片就全都没有页码，
    「目录 / 页面预览」也就无法定位。既然预处理已经产出了 PDF，这里直接用 pdfium
    取每页文本兜底：一个页面就是一块，``PageLocator`` 靠文本前缀就能把分片对回页。

    ``page_idx`` 从 0 起（与 ``content_list.page_idx`` 一致，定位器内部再 +1）。
    取不到文本的页（纯扫描件）跳过，不伪造页码。同步阻塞，调用方放线程池里跑。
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
