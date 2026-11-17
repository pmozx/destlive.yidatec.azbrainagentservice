"""文件类型嗅探：以内容魔数为准，扩展名只用于区分同类容器（doc/docx、xls/xlsx）。

为什么不信扩展名：业务系统上传的「.docx」可能是 OLE2 老格式、改名的 HTML，
甚至压缩包。按扩展名选择解析器/转换过滤器，最终会得到空白正文或直接失败。
这里只在魔数无法区分时才回落到扩展名（例如 OLE2 容器内的 Word/Excel/PPT
目录项偶有缺失），并始终给出「真实后缀」供 LibreOffice 临时文件命名使用。

``detect_document`` 不做解码以外的重活：ZIP 只读目录清单，HTML 只看前 4KB。
"""

from __future__ import annotations

import codecs
import io
import re
import zipfile
from enum import StrEnum
from pathlib import Path

from app.core.document.errors import DocumentPreprocessError


class DocumentKind(StrEnum):
    """嗅探出的真实文档类型（Office 具体到新旧格式，转换过滤器按家族选择）。"""

    PDF = "pdf"
    DOC = "doc"
    DOCX = "docx"
    XLS = "xls"
    XLSX = "xlsx"
    PPT = "ppt"
    PPTX = "pptx"
    RTF = "rtf"
    ODT = "odt"
    ODS = "ods"
    ODP = "odp"
    HTML = "html"
    MARKDOWN = "markdown"
    TEXT = "text"
    IMAGE = "image"
    UNKNOWN = "unknown"


# 文本解析器的解码顺序与 ``app.core.rag.parsers`` 保持一致
TEXT_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "gb18030")

_MARKDOWN_SUFFIXES: frozenset[str] = frozenset({".md", ".markdown"})
_HTML_SUFFIXES: frozenset[str] = frozenset({".html", ".htm", ".xhtml"})
_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {".txt", ".md", ".markdown", ".csv", ".log", ".json", ".yaml", ".yml"}
)

_PDF_MAGIC = b"%PDF-"
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_RTF_MAGIC = b"{\\rtf"

# OLE2 容器内的目录项名（UTF-16LE），用于区分老版本 Word/Excel/PPT
_OLE2_MARKERS: tuple[tuple[bytes, DocumentKind], ...] = (
    ("worddocument".encode("utf-16-le"), DocumentKind.DOC),
    ("workbook".encode("utf-16-le"), DocumentKind.XLS),
    ("book".encode("utf-16-le"), DocumentKind.XLS),
    ("powerpoint document".encode("utf-16-le"), DocumentKind.PPT),
)

_OFFICE_SUFFIX_KIND: dict[str, DocumentKind] = {
    ".doc": DocumentKind.DOC,
    ".docx": DocumentKind.DOCX,
    ".docm": DocumentKind.DOCX,
    ".xls": DocumentKind.XLS,
    ".xlsx": DocumentKind.XLSX,
    ".xlsm": DocumentKind.XLSX,
    ".ppt": DocumentKind.PPT,
    ".pptx": DocumentKind.PPTX,
    ".pptm": DocumentKind.PPTX,
    ".rtf": DocumentKind.RTF,
    ".odt": DocumentKind.ODT,
    ".ods": DocumentKind.ODS,
    ".odp": DocumentKind.ODP,
}

_KIND_SUFFIX: dict[DocumentKind, str] = {
    DocumentKind.PDF: ".pdf",
    DocumentKind.DOC: ".doc",
    DocumentKind.DOCX: ".docx",
    DocumentKind.XLS: ".xls",
    DocumentKind.XLSX: ".xlsx",
    DocumentKind.PPT: ".ppt",
    DocumentKind.PPTX: ".pptx",
    DocumentKind.RTF: ".rtf",
    DocumentKind.ODT: ".odt",
    DocumentKind.ODS: ".ods",
    DocumentKind.ODP: ".odp",
    DocumentKind.HTML: ".html",
    DocumentKind.MARKDOWN: ".md",
    DocumentKind.TEXT: ".txt",
}

_OFFICE_KINDS: frozenset[DocumentKind] = frozenset(
    {
        DocumentKind.DOC,
        DocumentKind.DOCX,
        DocumentKind.XLS,
        DocumentKind.XLSX,
        DocumentKind.PPT,
        DocumentKind.PPTX,
        DocumentKind.RTF,
        DocumentKind.ODT,
        DocumentKind.ODS,
        DocumentKind.ODP,
    }
)

_OFFICE_FAMILY: dict[DocumentKind, str] = {
    DocumentKind.DOC: "writer",
    DocumentKind.DOCX: "writer",
    DocumentKind.RTF: "writer",
    DocumentKind.ODT: "writer",
    DocumentKind.XLS: "calc",
    DocumentKind.XLSX: "calc",
    DocumentKind.ODS: "calc",
    DocumentKind.PPT: "impress",
    DocumentKind.PPTX: "impress",
    DocumentKind.ODP: "impress",
}

_HTML_MARKERS: tuple[bytes, ...] = (b"<!doctype html", b"<html", b"<head", b"<body")

_CHARSET_RE = re.compile(rb"""charset\s*=\s*["']?\s*([A-Za-z0-9._-]+)""", re.IGNORECASE)


def is_office(kind: DocumentKind) -> bool:
    """是否 Office 家族（需要 LibreOffice 转 PDF）。"""
    return kind in _OFFICE_KINDS


def office_family(kind: DocumentKind) -> str | None:
    """Office 家族：writer / calc / impress（决定 PDF 导出过滤器）。"""
    return _OFFICE_FAMILY.get(kind)


def real_suffix(kind: DocumentKind) -> str:
    """真实后缀：用于 LibreOffice 临时文件命名，避免扩展名与内容不符被判为损坏。"""
    return _KIND_SUFFIX.get(kind, "")


def decode_text(data: bytes) -> str | None:
    """按 UTF-8(BOM) → UTF-8 → GB18030 解码文本，全部失败返回 None。"""
    for encoding in TEXT_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def detect_html_charset(data: bytes) -> str:
    """识别 HTML 编码：BOM → ``<meta charset>`` → 默认 UTF-8（别名归一）。"""
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    match = _CHARSET_RE.search(data[:4096])
    if not match:
        return "utf-8"
    charset = match.group(1).decode("ascii", "ignore").strip().lower()
    if charset in {"gb2312", "gbk", "gb_2312-80"}:
        return "gb18030"
    return "utf-8" if charset == "utf8" else charset


def decode_html(data: bytes) -> tuple[str, str]:
    """解码 HTML，返回 ``(实际使用的编码, 文本)``；声明编码不可用时逐级回落。"""
    detected = detect_html_charset(data)
    for encoding in dict.fromkeys((detected, *TEXT_ENCODINGS)):
        try:
            return encoding, data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return "utf-8", data.decode("utf-8", errors="replace")


def detect_document(file_name: str, data: bytes) -> DocumentKind:
    """按内容嗅探文档类型；空文件直接拒绝，识别不了返回 ``UNKNOWN``。

    识别顺序即「魔数优先、扩展名兜底」：PDF → OLE2 → ZIP(OXML/ODF) → RTF →
    图片 → Markdown 后缀 → HTML（后缀或标记）→ 文本后缀。
    """
    if not data:
        raise DocumentPreprocessError("上传文件为空。")

    suffix = Path(file_name).suffix.lower()

    if _PDF_MAGIC in data[:1024]:
        return DocumentKind.PDF
    if data.startswith(_OLE2_MAGIC):
        return _detect_ole(data, suffix)
    if data.startswith(_ZIP_MAGIC):
        return _detect_zip(data, suffix)
    if data[:1024].lstrip().lower().startswith(_RTF_MAGIC):
        return DocumentKind.RTF
    if _is_image(data):
        return DocumentKind.IMAGE
    if suffix in _MARKDOWN_SUFFIXES and decode_text(data) is not None:
        return DocumentKind.MARKDOWN
    if suffix in _HTML_SUFFIXES or _looks_html(data):
        return DocumentKind.HTML
    if suffix in _TEXT_SUFFIXES and decode_text(data) is not None:
        return DocumentKind.TEXT
    return DocumentKind.UNKNOWN


def _detect_ole(data: bytes, suffix: str) -> DocumentKind:
    """OLE2 复合文档：目录项优先，缺失时按扩展名在 Word/Excel/PPT 里归类。"""
    lowered = data.lower()
    for marker, kind in _OLE2_MARKERS:
        if marker in lowered:
            return kind
    return _OFFICE_SUFFIX_KIND.get(suffix, DocumentKind.UNKNOWN)


def _detect_zip(data: bytes, suffix: str) -> DocumentKind:
    """ZIP 容器：OOXML 看顶层目录，ODF 看 ``mimetype``；损坏文件按未知处理。"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if "mimetype" in names:
                try:
                    mime = archive.read("mimetype").decode("ascii", "ignore").strip()
                except (KeyError, RuntimeError):
                    mime = ""
                if mime == "application/vnd.oasis.opendocument.text":
                    return DocumentKind.ODT
                if mime == "application/vnd.oasis.opendocument.spreadsheet":
                    return DocumentKind.ODS
                if mime == "application/vnd.oasis.opendocument.presentation":
                    return DocumentKind.ODP
            if any(name.startswith("word/") for name in names):
                return DocumentKind.DOCX
            if any(name.startswith("xl/") for name in names):
                return DocumentKind.XLSX
            if any(name.startswith("ppt/") for name in names):
                return DocumentKind.PPTX
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return DocumentKind.UNKNOWN
    return _OFFICE_SUFFIX_KIND.get(suffix, DocumentKind.UNKNOWN)


def _is_image(data: bytes) -> bool:
    if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"BM", b"II*\x00", b"MM\x00*")):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return data[:6] in (b"GIF87a", b"GIF89a")


def _looks_html(data: bytes) -> bool:
    head = data[:4096].lower()
    return any(marker in head for marker in _HTML_MARKERS)
