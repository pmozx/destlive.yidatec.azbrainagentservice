"""文档预处理工具包：嗅探、Office 转换编排与文本/HTML 编码归一。

离线可跑：不连数据库、不调用真实 LibreOffice。转换分支用假转换器注入
``OfficeConversion`` / 异常，命令行参数只做纯函数断言。
"""

import io
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.config.setting import settings
from app.core.document import (
    DocumentKind,
    DocumentPreprocessor,
    LibreOfficeConverter,
    OfficeConversion,
    PreprocessedDocument,
    UnsupportedDocumentError,
)
from app.core.document.converter import OfficeConversionError, OfficeTimeoutError, PasswordProtectedError
from app.core.document.errors import DocumentPreprocessError
from app.core.document.sniff import detect_document, is_office, office_family, real_suffix


def _zip_with(prefix: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{prefix}/content.xml", "<x/>")
    return buffer.getvalue()


def _minimal_pdf() -> bytes:
    """一页合法 PDF（xref 偏移按实际写入位置计算），供 pdfium 校验。"""
    content = b"BT /F1 24 Tf 20 100 Td (Hello) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return bytes(out)


class _FakeConverter:
    """按需返回固定 PDF 或抛指定异常的假转换器（接口与 LibreOfficeConverter 对齐）。"""

    def __init__(self, *, pdf: bytes | None = None, error: Exception | None = None) -> None:
        self._pdf = pdf
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def to_pdf(self, data: bytes, *, source_suffix: str, family: str) -> OfficeConversion:
        self.calls.append((source_suffix, family))
        if self._error is not None:
            raise self._error
        return OfficeConversion(pdf=self._pdf or _minimal_pdf(), binary="/fake/soffice", version="LibreOffice 7.4", elapsed_ms=7)


# ── 嗅探 ──────────────────────────────────────────────────────────────


def test_detect_uses_magic_over_extension() -> None:
    assert detect_document("a.pdf", b"%PDF-1.7\n") is DocumentKind.PDF
    assert detect_document("a.docx", _zip_with("word")) is DocumentKind.DOCX
    assert detect_document("a.xlsx", _zip_with("xl")) is DocumentKind.XLSX
    assert detect_document("a.pptx", _zip_with("ppt")) is DocumentKind.PPTX
    assert detect_document("a.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8) is DocumentKind.IMAGE
    assert detect_document("a.md", b"# title\n") is DocumentKind.MARKDOWN
    assert detect_document("a.txt", "中文".encode("gb18030")) is DocumentKind.TEXT


def test_detect_html_disguised_as_office() -> None:
    """网页另存为 .doc/.xls 时按 HTML 处理，不能交给 LibreOffice 硬转。"""
    payload = b"<!DOCTYPE html><html><body>report</body></html>"
    assert detect_document("report.doc", payload) is DocumentKind.HTML
    assert detect_document("report.xls", payload) is DocumentKind.HTML


def test_detect_ole2_family() -> None:
    word = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "worddocument".encode("utf-16-le") + b"\x00" * 8
    excel = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "workbook".encode("utf-16-le") + b"\x00" * 8
    assert detect_document("old.doc", word) is DocumentKind.DOC
    assert detect_document("old.xls", excel) is DocumentKind.XLS
    # 目录项缺失时用扩展名兜底
    bare = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32
    assert detect_document("legacy.xls", bare) is DocumentKind.XLS
    assert detect_document("legacy.unknown", bare) is DocumentKind.UNKNOWN


def test_detect_rejects_empty_and_unknown() -> None:
    with pytest.raises(DocumentPreprocessError):
        detect_document("empty.txt", b"")
    assert detect_document("a.bin", b"\x00\x01\x02\x03") is DocumentKind.UNKNOWN


def test_office_helpers() -> None:
    assert is_office(DocumentKind.DOCX)
    assert not is_office(DocumentKind.PDF)
    assert office_family(DocumentKind.XLSX) == "calc"
    assert office_family(DocumentKind.PPT) == "impress"
    assert office_family(DocumentKind.PDF) is None
    assert real_suffix(DocumentKind.DOCX) == ".docx"
    assert real_suffix(DocumentKind.MARKDOWN) == ".md"


# ── 预处理：文本 / HTML / 图片 ────────────────────────────────────────


def test_preprocess_markdown_normalizes_bom_and_newlines() -> None:
    result = DocumentPreprocessor(_FakeConverter()).process("guide.md", b"\xef\xbb\xbf# title\r\nline\r\n")
    assert isinstance(result, PreprocessedDocument)
    assert result.name == "guide.md"
    assert result.kind is DocumentKind.MARKDOWN
    assert result.data == b"# title\nline\n"
    assert result.converted is False
    assert result.warnings


def test_preprocess_html_detects_gbk_and_renames_mislabeled_text() -> None:
    raw = '<html><head><meta charset="gbk"></head><body>中文</body></html>'.encode("gbk")
    result = DocumentPreprocessor(_FakeConverter()).process("page.txt", raw)
    assert result.kind is DocumentKind.HTML
    assert result.name == "page.html"
    assert result.meta["source_encoding"] == "gb18030"
    assert "中文" in result.data.decode("utf-8")
    assert result.warnings and "gb18030" in result.warnings[0]


def test_preprocess_text_encoding_normalized() -> None:
    result = DocumentPreprocessor(_FakeConverter()).process("data.csv", "名称,数量".encode("gb18030"))
    assert result.kind is DocumentKind.TEXT
    assert result.name == "data.csv"
    assert result.data.decode("utf-8") == "名称,数量"
    assert result.warnings


def test_preprocess_image_passthrough() -> None:
    payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    result = DocumentPreprocessor(_FakeConverter()).process("logo.png", payload)
    assert result.kind is DocumentKind.IMAGE
    assert result.data == payload
    assert result.converted is False


def test_preprocess_unknown_raises() -> None:
    with pytest.raises(UnsupportedDocumentError):
        DocumentPreprocessor(_FakeConverter()).process("blob.bin", b"\x00\x01\x02")


def test_preprocess_disabled_passes_through(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_ENABLE", False)
    result = DocumentPreprocessor(_FakeConverter()).process("blob.bin", b"\x00\x01\x02")
    assert result.kind is DocumentKind.UNKNOWN
    assert result.data == b"\x00\x01\x02"


# ── 预处理：Office 分支 ───────────────────────────────────────────────


def test_preprocess_office_converts_to_pdf() -> None:
    converter = _FakeConverter()
    result = DocumentPreprocessor(converter).process("报表.docx", _zip_with("word"))
    assert converter.calls == [(".docx", "writer")]
    assert result.name == "报表.pdf"
    assert result.kind is DocumentKind.DOCX
    assert result.converted is True
    assert result.is_pdf is True
    assert result.data.startswith(b"%PDF-")
    assert result.meta["pages"] == 1
    assert "LibreOffice" in (result.engine or "")


def test_preprocess_office_falls_back_on_conversion_error(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_OFFICE_FALLBACK", True)
    payload = _zip_with("xl")
    result = DocumentPreprocessor(_FakeConverter(error=OfficeConversionError())).process("表.xlsx", payload)
    assert result.converted is False
    assert result.name == "表.xlsx"
    assert result.data == payload
    assert result.kind is DocumentKind.XLSX
    assert result.warnings and "转 PDF 失败" in result.warnings[0]


def test_preprocess_office_fallback_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_OFFICE_FALLBACK", False)
    with pytest.raises(OfficeConversionError):
        DocumentPreprocessor(_FakeConverter(error=OfficeConversionError())).process("a.docx", _zip_with("word"))


def test_preprocess_office_timeout_never_falls_back_when_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_OFFICE_FALLBACK", False)
    with pytest.raises(OfficeTimeoutError):
        DocumentPreprocessor(_FakeConverter(error=OfficeTimeoutError())).process("a.pptx", _zip_with("ppt"))


def test_preprocess_encrypted_office_fails_even_with_fallback(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_OFFICE_FALLBACK", True)
    with pytest.raises(PasswordProtectedError):
        DocumentPreprocessor(_FakeConverter(error=PasswordProtectedError())).process("a.doc", _zip_with("word"))


def test_preprocess_office_disabled_passes_through(monkeypatch) -> None:
    monkeypatch.setattr(settings, "PREPROCESS_OFFICE_ENABLE", False)
    payload = _zip_with("word")
    result = DocumentPreprocessor(_FakeConverter()).process("a.docx", payload)
    assert result.data == payload
    assert result.converted is False
    assert result.warnings and "未启用" in result.warnings[0]


# ── 预处理：PDF 校验 ──────────────────────────────────────────────────


def test_preprocess_pdf_passes_through_and_counts_pages() -> None:
    pdf = _minimal_pdf()
    result = DocumentPreprocessor(_FakeConverter()).process("manual.pdf", pdf)
    assert result.kind is DocumentKind.PDF
    assert result.data == pdf
    assert result.meta["pages"] == 1
    assert result.converted is False


def test_preprocess_rejects_broken_pdf() -> None:
    with pytest.raises(DocumentPreprocessError):
        DocumentPreprocessor(_FakeConverter()).process("broken.pdf", b"%PDF-1.4\nnot really a pdf")


# ── 转换器命令行（纯函数） ────────────────────────────────────────────


def test_build_command_uses_family_filter_and_profile_uri(tmp_path: Path) -> None:
    command = LibreOfficeConverter.build_command(
        "/usr/bin/soffice",
        input_path=tmp_path / "source.docx",
        output_dir=tmp_path / "out",
        profile_dir=tmp_path / "profile",
        family="writer",
        single_page=True,
    )
    assert command[0] == "/usr/bin/soffice"
    assert any(item.startswith("-env:UserInstallation=file:///") for item in command)
    assert "--headless" in command
    assert command[command.index("--convert-to") + 1] == "pdf:writer_pdf_Export"


def test_build_command_excel_single_page(tmp_path: Path) -> None:
    command = LibreOfficeConverter.build_command(
        "soffice",
        input_path=tmp_path / "source.xlsx",
        output_dir=tmp_path / "out",
        profile_dir=tmp_path / "profile",
        family="calc",
        single_page=True,
    )
    target = command[command.index("--convert-to") + 1]
    assert target.startswith("pdf:calc_pdf_Export:")
    assert "SinglePageSheets" in target

    plain = LibreOfficeConverter.build_command(
        "soffice",
        input_path=tmp_path / "source.xlsx",
        output_dir=tmp_path / "out",
        profile_dir=tmp_path / "profile",
        family="calc",
        single_page=False,
    )
    assert plain[plain.index("--convert-to") + 1] == "pdf:calc_pdf_Export"


def test_converter_detect_respects_configured_binary(tmp_path: Path) -> None:
    executable = tmp_path / "soffice"
    executable.write_bytes(b"")
    converter = LibreOfficeConverter(soffice_bin=str(executable))
    assert converter.detect() == str(executable)
    assert converter.available is True


def test_converter_detect_falls_back_when_configured_path_missing(tmp_path: Path, monkeypatch) -> None:
    """配置写错不能一票否决：解析不到就继续按候选路径自动探测。"""
    from app.core.document import converter as converter_module

    fallback = tmp_path / "soffice"
    fallback.write_bytes(b"")
    monkeypatch.setattr(converter_module, "_COMMON_BINARIES", (str(fallback),))
    monkeypatch.setattr(converter_module, "_windows_candidates", lambda: ())
    monkeypatch.setattr(converter_module.shutil, "which", lambda name: None)

    converter = LibreOfficeConverter(soffice_bin=str(tmp_path / "missing"))
    assert converter.detect() == str(fallback)


def test_converter_detect_without_any_candidate(tmp_path: Path, monkeypatch) -> None:
    from app.core.document import converter as converter_module

    monkeypatch.setattr(converter_module, "_COMMON_BINARIES", ())
    monkeypatch.setattr(converter_module, "_windows_candidates", lambda: ())
    monkeypatch.setattr(converter_module.shutil, "which", lambda name: None)

    missing = LibreOfficeConverter(soffice_bin=str(tmp_path / "missing"))
    assert missing.detect() is None
    assert missing.available is False


def test_converter_resolves_extensionless_path_on_windows(tmp_path: Path) -> None:
    """Windows 配置 ...\\program\\soffice（少写 .com/.exe）也应能解析。"""
    if os.name != "nt":
        pytest.skip("PATHEXT 扩展名补全是 Windows 行为")
    target = tmp_path / "soffice.com"
    target.write_bytes(b"")
    converter = LibreOfficeConverter(soffice_bin=str(tmp_path / "soffice"))
    resolved = converter.detect()
    assert resolved is not None
    # which 会把扩展名按 PATHEXT 里的写法返回（.COM），Windows 文件系统不区分大小写
    assert Path(resolved).name.lower() == "soffice.com"


def test_probe_version_uses_console_wrapper_on_windows(tmp_path: Path, monkeypatch) -> None:
    """soffice.exe 是 GUI 子系统，--version 无输出；同目录 .com 才是控制台入口。"""
    if os.name != "nt":
        pytest.skip("soffice.exe/.com 差异只在 Windows 存在")
    from app.core.document import converter as converter_module

    exe = tmp_path / "soffice.exe"
    exe.write_bytes(b"")
    (tmp_path / "soffice.com").write_bytes(b"")
    calls: list[str] = []

    def fake_run(command, **kwargs):
        calls.append(command[0])
        stdout = b"LibreOffice 26.8\n" if command[0].endswith(".com") else b""
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(converter_module.subprocess, "run", fake_run)
    converter_module._probe_version.cache_clear()
    try:
        assert converter_module._probe_version(str(exe)) == "LibreOffice 26.8"
    finally:
        converter_module._probe_version.cache_clear()
    assert calls == [str(tmp_path / "soffice.com")]
