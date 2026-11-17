"""归一化 PDF 的预览与页码回退：同源预览路径 + MinerU 无版面块时的页码兜底。"""

from app.core.rag.page_render import extract_page_map
from app.modules.kb.parse_job.admin_service import preprocess_preview_path
from app.utils.page_locator import PageLocator


def _text_pdf(*pages: str) -> bytes:
    """构造每页一段文字的合法 PDF（xref 偏移按实际写入位置计算）。"""
    font_id = 3 + 2 * len(pages)
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids ["
        + b" ".join(f"{3 + 2 * index} 0 R".encode() for index in range(len(pages)))
        + b"] /Count "
        + str(len(pages)).encode()
        + b" >>",
    ]
    for index, text in enumerate(pages):
        content = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents {4 + 2 * index} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return bytes(out)


# ── 页码回退 ──────────────────────────────────────────────────────────


def test_extract_page_map_reads_each_page() -> None:
    """每页文本一块、page_idx 从 0 起（与 MinerU content_list 同口径）。"""
    rows = extract_page_map(_text_pdf("Alpha page content", "Beta page content"))
    assert [page for _, page in rows] == [0, 1]
    assert "Alpha" in rows[0][0]
    assert "Beta" in rows[1][0]


def test_page_locator_maps_chunks_with_pdf_text() -> None:
    """MinerU 没给版面块时，靠 PDF 每页文本仍能把分片对回页码。"""
    locator = PageLocator(extract_page_map(_text_pdf("Alpha page content", "Beta page content")))
    assert locator.locate("Beta page content 的后续正文") == 2
    assert locator.locate("Alpha page content 的后续正文") == 1


def test_extract_page_map_skips_blank_pages() -> None:
    """取不到文本的页不伪造页码：空白页不产生映射项。"""
    rows = extract_page_map(_text_pdf("", "Only second page"))
    assert rows == [("Only second page", 1)]


# ── 步骤预览路径 ──────────────────────────────────────────────────────


def test_preprocess_preview_path_is_same_origin() -> None:
    """预览路径指向本服务而非对象存储：pdf.js 同源取流，不受桶 CORS 限制。"""
    assert preprocess_preview_path("job-1", 2) == "/kb/parse-jobs/preprocess/job-1/preview?attempt=2"


def test_preprocess_preview_path_escapes_job_id() -> None:
    """job_id 进 URL 前做转义，避免路径穿越或查询串污染。"""
    assert preprocess_preview_path("../evil", 1) == "/kb/parse-jobs/preprocess/..%2Fevil/preview?attempt=1"


def test_preprocess_preview_path_clamps_attempt() -> None:
    assert preprocess_preview_path("job-1", 0) == "/kb/parse-jobs/preprocess/job-1/preview?attempt=1"
