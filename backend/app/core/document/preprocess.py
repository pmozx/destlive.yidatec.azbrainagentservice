"""文档预处理统一入口：把任意输入归一成「解析器擅长」的形态。

分流规则：

- Office（doc/docx/xls/xlsx/ppt/pptx，含宏格式与 rtf/odf）→ LibreOffice 高保真转 PDF，
  后续流水线全部按 PDF 解析；Excel 默认单页工作表导出，保证宽高一致；
- PDF → 校验文件头、页数、加密状态后原样透传；
- HTML → 识别编码（BOM / ``<meta charset>`` / UTF-8 / GB18030）并归一为 UTF-8；
- Markdown / TXT / CSV / JSON / YAML → 去 BOM、换行归一、编码归一为 UTF-8；
- 图片 → 头校验后透传；未知类型 → 可读 415。

本模块不做解析：内容提取仍由 ``app.core.rag`` 的解析器完成，这里只负责
「让解析器拿到它能正确处理的那份字节」。同步阻塞，异步链路请用 ``asyncio.to_thread``。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config.setting import settings
from app.core.document.converter import LibreOfficeConverter, OfficeConversion
from app.core.document.errors import (
    DocumentPreprocessError,
    OfficeConversionError,
    OfficeTimeoutError,
    OfficeUnavailableError,
    PasswordProtectedError,
    UnsupportedDocumentError,
)
from app.core.document.sniff import (
    DocumentKind,
    decode_html,
    decode_text,
    detect_document,
    is_office,
    office_family,
    real_suffix,
)
from app.core.logger import logger

# MinerU 免 token 的 flash 模式限制（见 core/clients/mineru.py 的模式说明），只用于告警
_FLASH_MAX_BYTES = 10 * 1024 * 1024
_FLASH_MAX_PAGES = 20

_MARKDOWN_SUFFIXES = (".md", ".markdown")
_HTML_SUFFIXES = (".html", ".htm")


@dataclass(frozen=True)
class PreprocessedDocument:
    """预处理产物：``name`` 是后续解析要用的文件名（Office 已改成 .pdf）。"""

    name: str
    data: bytes
    kind: DocumentKind
    original_name: str
    converted: bool = False
    engine: str | None = None
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def suffix(self) -> str:
        return Path(self.name).suffix.lower()

    @property
    def is_pdf(self) -> bool:
        """后续解析能否按 PDF 处理（原件为 PDF 或已转换成功）。"""
        return self.kind is DocumentKind.PDF or self.converted


class DocumentPreprocessor:
    """预处理编排器：按嗅探结果分流，产出 :class:`PreprocessedDocument`。"""

    def __init__(self, converter: LibreOfficeConverter | None = None) -> None:
        self.converter = converter or LibreOfficeConverter()

    def process(self, file_name: str, data: bytes) -> PreprocessedDocument:
        """同步执行预处理；总开关关闭时原样透传（与接入前行为一致）。"""
        started = time.monotonic()
        if not settings.PREPROCESS_ENABLE:
            return PreprocessedDocument(
                name=file_name,
                data=data,
                kind=DocumentKind.UNKNOWN,
                original_name=file_name,
                elapsed_ms=_elapsed_ms(started),
            )

        kind = detect_document(file_name, data)
        if kind is DocumentKind.UNKNOWN:
            raise UnsupportedDocumentError()

        if is_office(kind):
            return self._office(file_name, data, kind, started)
        if kind is DocumentKind.PDF:
            return self._pdf(file_name, data, started)
        if kind is DocumentKind.HTML:
            return self._html(file_name, data, started)
        if kind in (DocumentKind.MARKDOWN, DocumentKind.TEXT):
            return self._text(file_name, data, kind, started)
        # 图片：魔数已校验，原样交给 MinerU
        return self._passthrough(file_name, data, kind, started, meta={"pages": 0})

    def _office(
        self, file_name: str, data: bytes, kind: DocumentKind, started: float
    ) -> PreprocessedDocument:
        if not settings.PREPROCESS_OFFICE_ENABLE:
            return self._passthrough(
                file_name,
                data,
                kind,
                started,
                warnings=("Office 转 PDF 未启用，按原文件解析。",),
            )
        try:
            conversion: OfficeConversion = self.converter.to_pdf(
                data, source_suffix=real_suffix(kind), family=office_family(kind) or "writer"
            )
            pages = self._pdf_pages(conversion.pdf, converted=True)
        except PasswordProtectedError:
            raise
        except (OfficeUnavailableError, OfficeConversionError, OfficeTimeoutError) as exc:
            if not settings.PREPROCESS_OFFICE_FALLBACK:
                raise
            logger.warning(
                "Office 转 PDF 失败，回退原文件解析（file={} kind={}）：{}",
                file_name,
                kind,
                exc,
            )
            return self._passthrough(
                file_name,
                data,
                kind,
                started,
                warnings=(f"Office 转 PDF 失败（{exc.msg}），已按原文件继续解析。",),
            )

        name = f"{Path(file_name).stem or 'document'}.pdf"
        warnings = self._size_warnings(conversion.pdf, pages)
        return PreprocessedDocument(
            name=name,
            data=conversion.pdf,
            kind=kind,
            original_name=file_name,
            converted=True,
            engine=conversion.version or "LibreOffice",
            elapsed_ms=_elapsed_ms(started),
            warnings=tuple(warnings),
            meta={
                "source_kind": str(kind),
                "source_suffix": real_suffix(kind),
                "family": office_family(kind),
                "pages": pages,
                "input_bytes": len(data),
                "output_bytes": len(conversion.pdf),
                "conversion_ms": conversion.elapsed_ms,
                "binary": conversion.binary,
            },
        )

    def _pdf(self, file_name: str, data: bytes, started: float) -> PreprocessedDocument:
        pages = self._pdf_pages(data, converted=False)
        return PreprocessedDocument(
            name=file_name,
            data=data,
            kind=DocumentKind.PDF,
            original_name=file_name,
            elapsed_ms=_elapsed_ms(started),
            warnings=tuple(self._size_warnings(data, pages)),
            meta={"pages": pages, "input_bytes": len(data), "output_bytes": len(data)},
        )

    def _html(self, file_name: str, data: bytes, started: float) -> PreprocessedDocument:
        charset, text = decode_html(data)
        normalized = _normalize_newlines(_strip_bom(text))
        suffix = Path(file_name).suffix.lower()
        name = file_name if suffix in _HTML_SUFFIXES else f"{Path(file_name).stem or 'document'}.html"
        warnings = [] if charset in ("utf-8", "utf-8-sig") else [f"HTML 原编码 {charset}，已归一为 UTF-8。"]
        return PreprocessedDocument(
            name=name,
            data=normalized.encode("utf-8"),
            kind=DocumentKind.HTML,
            original_name=file_name,
            elapsed_ms=_elapsed_ms(started),
            warnings=tuple(warnings),
            meta={"encoding": "utf-8", "source_encoding": charset, "input_bytes": len(data)},
        )

    def _text(
        self, file_name: str, data: bytes, kind: DocumentKind, started: float
    ) -> PreprocessedDocument:
        text = decode_text(data)
        if text is None:
            raise UnsupportedDocumentError("无法识别文本编码（已尝试 UTF-8/GB18030）。")
        normalized = _normalize_newlines(_strip_bom(text))
        suffix = Path(file_name).suffix.lower()
        name = file_name
        if kind is DocumentKind.MARKDOWN and suffix not in _MARKDOWN_SUFFIXES:
            name = f"{Path(file_name).stem or 'document'}.md"
        warnings = () if data == normalized.encode("utf-8") else ("文本编码已归一为 UTF-8。",)
        return PreprocessedDocument(
            name=name,
            data=normalized.encode("utf-8"),
            kind=kind,
            original_name=file_name,
            elapsed_ms=_elapsed_ms(started),
            warnings=warnings,
            meta={"encoding": "utf-8", "input_bytes": len(data)},
        )

    def _passthrough(
        self,
        file_name: str,
        data: bytes,
        kind: DocumentKind,
        started: float,
        *,
        warnings: tuple[str, ...] = (),
        meta: dict[str, Any] | None = None,
    ) -> PreprocessedDocument:
        return PreprocessedDocument(
            name=file_name,
            data=data,
            kind=kind,
            original_name=file_name,
            elapsed_ms=_elapsed_ms(started),
            warnings=warnings,
            meta=dict(meta or {"input_bytes": len(data)}),
        )

    @staticmethod
    def _pdf_pages(data: bytes, *, converted: bool) -> int:
        """用 ``pypdfium2`` 校验 PDF 可打开且页数 > 0（同时识别加密/损坏）。"""
        import pypdfium2 as pdfium

        document = None
        try:
            document = pdfium.PdfDocument(data)
            pages = len(document)
        except Exception as exc:  # noqa: BLE001 pdfium 抛的是底层 PdfiumError
            message = str(exc).lower()
            if "password" in message or "encrypted" in message:
                raise PasswordProtectedError() from exc
            if converted:
                raise OfficeConversionError("转换结果不是可读的 PDF，已按转换失败处理。") from exc
            raise DocumentPreprocessError("PDF 无法打开：文件可能已损坏或加密。") from exc
        finally:
            if document is not None:
                document.close()
        if pages <= 0:
            if converted:
                raise OfficeConversionError("转换结果 PDF 没有有效页面。")
            raise DocumentPreprocessError("PDF 没有有效页面。")
        return pages

    @staticmethod
    def _size_warnings(pdf: bytes, pages: int) -> list[str]:
        warnings: list[str] = []
        limit = settings.PREPROCESS_MAX_PDF_BYTES
        if len(pdf) > limit:
            warnings.append(
                f"PDF 大小 {len(pdf) / (1024 * 1024):.1f}MB，超过告警阈值 {limit // (1024 * 1024)}MB。"
            )
        flash_mode = not (settings.MINERU_API_TOKEN or "").strip()
        if flash_mode and (len(pdf) > _FLASH_MAX_BYTES or pages > _FLASH_MAX_PAGES):
            warnings.append("PDF 超出 MinerU flash 限制（≤10MB 且 ≤20 页），建议配置 MINERU_API_TOKEN 走精准解析。")
        return warnings


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _strip_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")
