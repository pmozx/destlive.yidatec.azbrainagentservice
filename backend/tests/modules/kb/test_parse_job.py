"""kb 解析链路：#01 受理 → 后台解析 → #02 轮询结果。

解析任务跑在请求之外（自开短事务回写状态），所以这里验的是**跨请求的状态迁移**：
受理回执、幂等回放、前置校验归口（4xx 在 202 之前）、以及拉取超限必须立刻中断。
"""

import asyncio
import json
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.config.setting import settings
from app.core.agents import PURPOSE_PARSE_SUGGESTED, SCENES, SceneAssets, build_profile
from app.core.clients.s3 import S3ClientError
from app.core.rag import TextChunk, embedding_text, split_text
from app.core.rag.chunker import count_tokens
from app.core.rag.page_render import (
    PdfPageOutOfRangeError,
    RenderedPage,
    render_pdf_page,
    render_pdf_pages,
)
from app.core.security_signature import build_signed_headers
from app.modules.kb.parse_job import faq_answer, pipeline, runner as runner_module
from app.modules.kb.parse_job.page_marks import (
    PAGE_MARKER_RE,
    mark_pages,
    strip_markers,
)
from app.modules.kb.parse_job.pipeline import ParseFileTooLargeError, fetch_file
from app.modules.kb.parse_result import preview
from app.modules.system.prompt_template.service import RenderedPrompt
from app.modules_api.base import errors as contract_errors
from app.scripts.contract.mock_gsi import FileServer

from tests.support import call, requires_db


def _parse_payload(job_id: str, file_url: str, **overrides: Any) -> bytes:
    """构造 #01 正文（字段与手册 §六.01 一致）；overrides 用于负向用例。"""
    payload: dict[str, Any] = {
        "job_id": job_id,
        "doc_id": "doc-001",
        "version_id": "v1",
        "file_url": file_url,
        "file_name": "vpn-guide.md",
        "options": {"chunk": True, "language": "zh"},
        "tenant_id": "gsi-default",
        "resource_type": "document",
        "file_size": 1024,
        "metadata": {"title": "VPN 申请操作手册"},
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False).encode()


def _signed_headers(method: str, path: str, *, body: bytes = b"") -> dict[str, str]:
    """每次单发一个新 nonce：幂等回放用例必须绕过「nonce 重放」这层拒绝。"""
    return build_signed_headers(
        settings.CONTRACT_V1_SHARED_SECRET,
        client_id=settings.CONTRACT_V1_CLIENT_ID,
        method=method,
        path=path,
        body=body,
        nonce=f"parse-{uuid.uuid4().hex}",
    )


async def _cleanup_parse_job(job_id: str) -> None:
    """清掉任务行、产物与幂等台账，避免用例互相污染（解析链路没有业务删除入口）。"""
    from sqlalchemy import delete

    from app.core.database import async_session_factory
    from app.modules.kb.parse_job.model import KbParseJobModel
    from app.modules.kb.parse_result.model import KbParseResultModel
    from app.modules.system.idempotency.model import SystemIdempotencyModel

    async with async_session_factory() as session:
        await session.execute(delete(KbParseResultModel).where(KbParseResultModel.job_id == job_id))
        await session.execute(delete(KbParseJobModel).where(KbParseJobModel.uuid == job_id))
        await session.execute(delete(SystemIdempotencyModel).where(SystemIdempotencyModel.biz_id == job_id))
        await session.commit()


@requires_db
async def test_parse_job_accepts_then_reaches_succeeded(monkeypatch) -> None:
    """#01 202 受理 → 后台解析 → #02 拿到 succeeded 与完整切片（无向量、pages=[]）。"""
    _stub_scenes(monkeypatch, "parse-suggest")
    _stub_chat_model(
        monkeypatch,
        suggest_answer='{"title": "VPN 申请操作手册", "summary": "开通说明", "tags": ["VPN"], "doc_type": "Runbook"}',
    )
    job_id = f"parse-{uuid.uuid4().hex[:12]}"
    try:
        with FileServer() as server:
            body = _parse_payload(job_id, server.url)
            created = await call(
                "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
            )
            assert created.status_code == 202
            receipt = created.json()
            assert receipt["job_id"] == job_id
            assert receipt["status"] in {"queued", "running", "succeeded"}

            detail = await call(
                "GET", f"/v1/parse/jobs/{job_id}", headers=_signed_headers("GET", f"/v1/parse/jobs/{job_id}")
            )
            assert detail.status_code == 200
            payload = detail.json()
            assert payload["status"] == "succeeded"
            assert payload["progress"] == 100
            assert payload["result"]["file_name"] == "vpn-guide.md"
            assert payload["result"]["pages"] == []
            # .md 没有版面块：页码口径由一条告警说清，切片页码统一为 1
            assert payload["result"]["warnings"] == [
                "该文档无分页信息，页码统一记为第 1 页。"
            ]
            assert payload["result"]["chunks"]
            first_chunk = payload["result"]["chunks"][0]
            assert first_chunk["seq"] == 1
            assert first_chunk["source_type"] == "text"
            assert first_chunk["content"]
            assert (first_chunk["page_from"], first_chunk["page_to"]) == (1, 1)
    finally:
        await _cleanup_parse_job(job_id)


@requires_db
async def test_parse_job_replay_returns_same_receipt() -> None:
    """同 job_id + 同正文重试直接回放首次 202 回执，不重复建任务/写产物。"""
    job_id = f"parse-{uuid.uuid4().hex[:12]}"
    try:
        with FileServer() as server:
            body = _parse_payload(job_id, server.url)
            first = await call(
                "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
            )
            second = await call(
                "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
            )
            assert first.status_code == 202
            assert second.status_code == 202
            assert second.json() == first.json()
    finally:
        await _cleanup_parse_job(job_id)


@requires_db
async def test_parse_job_rejects_invalid_requests() -> None:
    """FAQ 条件必填 / 类型白名单 / 声明大小三类前置校验都在 202 之前归口成 4xx。"""
    faq_job = f"parse-{uuid.uuid4().hex[:12]}"
    body = _parse_payload(faq_job, "http://127.0.0.1:9/unused.md", resource_type="faq")
    response = await call(
        "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == contract_errors.INVALID_REQUEST
    assert "prompt_text" in response.json()["error"]["message"]

    suffix_job = f"parse-{uuid.uuid4().hex[:12]}"
    body = _parse_payload(suffix_job, "http://127.0.0.1:9/unused.exe", file_name="setup.exe")
    response = await call(
        "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == contract_errors.INVALID_REQUEST
    assert ".exe" in response.json()["error"]["message"]

    size_job = f"parse-{uuid.uuid4().hex[:12]}"
    body = _parse_payload(size_job, "http://127.0.0.1:9/unused.md", file_size=settings.PARSE_MAX_FILE_BYTES + 1)
    response = await call(
        "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == contract_errors.PAYLOAD_TOO_LARGE


async def test_fetch_file_stops_at_limit() -> None:
    """实际拉取超过上限立刻中断（不能等整个文件读完再判断，否则单文件上限形同虚设）。"""
    with FileServer() as server:
        with pytest.raises(ParseFileTooLargeError):
            await fetch_file(server.url, max_bytes=64)


def test_split_text_assigns_section_heading() -> None:
    """分片回填 Markdown 标题路径（#02 的 chunks[].heading 依赖它）。

    分片处理应是「一级 > 二级」的面包屑：只存叶子标题会让同名小节无法区分。
    """
    chunks = split_text(
        "# 一级标题\n\n" + "第一段正文内容。" * 5 + "\n\n## 申请流程\n\n" + "第二段正文内容。" * 5,
        chunk_size=40,
        overlap=10,
    )
    headings = [chunk.meta.get("section_title") for chunk in chunks]
    assert "一级标题" in headings
    assert "一级标题 > 申请流程" in headings


def test_split_text_keeps_table_whole_and_repeats_header() -> None:
    """表格按行切时每片重附表头：丢了表头的数据行在检索里没有主语。"""
    header = "| 环节 | 时限 | 责任人 |\n| --- | --- | --- |\n"
    rows = "".join(f"| 三级审批第{index}步 | {index}个工作日 | 部门负责人 |\n" for index in range(1, 60))
    chunks = split_text(f"## 审批时限\n\n{header}{rows}", chunk_size=300, overlap=30)

    assert len(chunks) > 1, "用例依赖超长表格被切成多片"
    for chunk in chunks:
        assert "| 环节 | 时限 | 责任人 |" in chunk.content, "每片都必须带表头"
        assert "| --- | --- | --- |" in chunk.content


def test_split_text_keeps_code_fence_atomic() -> None:
    """围栏代码块是逻辑整体：不得因跨过分片长度而从中间劈开。"""
    code = "```python\n" + "\n".join(f"result_{index} = compute({index})" for index in range(15)) + "\n```"
    chunks = split_text(f"# 示例\n\n{code}", chunk_size=120, overlap=20)

    whole = [chunk.content for chunk in chunks if "```python" in chunk.content]
    assert len(whole) == 1, "代码块应完整落在同一个切片内"
    assert whole[0].count("```") == 2, "起止围栏必须在同一片"



def test_split_text_keeps_short_html_table_atomic() -> None:
    """不超过分片长度的 HTML 表格整块保留：不为了凑尺寸把标签拆开。"""
    rows = "".join(f"<tr><td>第{index}步</td><td>{index}天</td></tr>" for index in range(1, 4))
    table = f"<table><tr><th>环节</th><th>时限</th></tr>{rows}</table>"
    chunks = split_text(f"# 流程\n\n{table}", chunk_size=400, overlap=30)

    whole = [chunk.content for chunk in chunks if "<table>" in chunk.content]
    assert len(whole) == 1, "短表格应完整落在同一个切片内"
    assert whole[0].count("</table>") == 1


def test_split_text_splits_long_html_table_by_row() -> None:
    """超长 HTML 表格按 ``<tr>`` 切：每片自带开闭标签与表头，数据行不丢。

    MinerU 还原的表格常常整张没有换行，按行号切不动；切完必须让每片都能独立读懂，
    否则丢掉表头的数据行在检索里等于没有主语。
    """
    rows = "".join(f"<tr><td>第{index}步</td><td>{index}天</td></tr>" for index in range(1, 40))
    table = f"<table><thead><tr><th>环节</th><th>时限</th></tr></thead>{rows}</table>"
    chunks = split_text(f"# 流程\n\n{table}", chunk_size=200, overlap=30)

    pieces = [chunk.content for chunk in chunks if "<table" in chunk.content]
    assert len(pieces) > 1, "超长 HTML 表格应被切开"
    for piece in pieces:
        assert piece.count("<table") == 1 and piece.count("</table>") == 1
        assert "<thead>" in piece and "环节" in piece
    joined = "".join(pieces)
    assert "第1步" in joined and "第39步" in joined


def test_embed_text_prepends_heading_path() -> None:
    """向量化输入拼上标题路径：落库正文不变，只有送模型的文本带路径。"""
    chunks = split_text("# 一级\n\n## 二级\n\n这一段正文用于验证拼接口径。", chunk_size=800, overlap=0)
    body = next(chunk for chunk in chunks if "这一段正文" in chunk.content)

    assert body.meta["section_title"] == "一级 > 二级"
    assert body.content.startswith("# 一级")
    assert body.embed_text == f"一级 > 二级\n{body.content}"


def test_embed_text_falls_back_to_content_without_heading() -> None:
    """没有标题路径时原样返回，不留下空行前缀。"""
    assert embedding_text("正文", None) == "正文"
    assert embedding_text("正文", "   ") == "正文"


def test_render_pdf_pages_returns_png() -> None:
    """PDF 页图渲染返回契约所需的页码/宽高，以及可解码的 PNG 字节。"""
    import io

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    page = document.new_page(120, 200)
    page.gen_content()
    buffer = io.BytesIO()
    document.save(buffer)
    page.close()
    document.close()

    rendered = render_pdf_pages(buffer.getvalue(), max_pages=1, scale=1)
    assert rendered.total_pages == 1
    assert len(rendered.pages) == 1
    first = rendered.pages[0]
    assert (first.page_no, first.width, first.height) == (1, 120, 200)
    assert first.data.startswith(b"\x89PNG\r\n\x1a\n")


def _multipage_pdf(pages: int, *, width: int = 120, height: int = 200) -> bytes:
    """现场造一份 N 页小 PDF：页图用例要数得清「一共几页、渲染了几页」。"""
    import io

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        page = document.new_page(width, height)
        page.gen_content()
        page.close()
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    return buffer.getvalue()


class _FakeS3:
    """对象存储替身：只记录上传并回报可预期的预签名地址，避免用例真的走网络。

    ``metadata`` 按对象键留存自定义元数据：按需页图接口靠它判断「这张图已经有宽高」，
    于是不必为了回四个字段再把整份 PDF 下一遍。
    """

    def __init__(self) -> None:
        self.uploads: list[tuple[str, int, str | None]] = []
        self.metadata: dict[str, dict[str, str]] = {}

    def upload_bytes(
        self,
        data: bytes,
        object_key: str,
        *,
        content_type: str | None = None,
        metadata: dict[str, Any] | None = None,
        **_: Any,
    ) -> str:
        self.uploads.append((object_key, len(data), content_type))
        self.metadata[object_key] = {key: str(value) for key, value in (metadata or {}).items()}
        return object_key

    def stat_object(self, object_key: str) -> dict[str, Any]:
        """与真实客户端同口径：不存在抛 ``S3ClientError``，存在回元信息字典。"""
        if object_key not in self.metadata:
            raise S3ClientError(f"读取对象元信息失败: 404 {object_key}")
        return {
            "size": 0,
            "content_type": "image/png",
            "last_modified": None,
            "etag": "fake",
            "metadata": self.metadata[object_key],
        }

    def presign_get(self, object_key: str, expires_in: int | None = None) -> str:
        return f"https://obs.example.com/{object_key}?X-Amz-Expires={expires_in}"


async def test_build_pages_uploads_previews_to_object_storage(monkeypatch) -> None:
    """PDF 页图上传对象存储并返回预签名 URL；object_key 随产物落库，对外投影时被剔除。"""
    import io

    import pypdfium2 as pdfium

    fake = _FakeS3()
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_SCALE", 1.0)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_TTL_SECONDS", 600)
    monkeypatch.setattr(preview, "get_s3_client", lambda: fake)

    document = pdfium.PdfDocument.new()
    page = document.new_page(120, 200)
    page.gen_content()
    buffer = io.BytesIO()
    document.save(buffer)
    page.close()
    document.close()

    pages, page_warnings, page_error = await pipeline.build_pages("job-preview", buffer.getvalue())
    assert page_warnings == []
    assert page_error is None
    assert [(key, content_type) for key, _, content_type in fake.uploads] == [
        ("parse-previews/job-preview/page-1.png", "image/png")
    ]
    # 预渲染也把宽高写进对象元数据：两条路径产出的对象可互换，按需接口读得到
    assert fake.metadata["parse-previews/job-preview/page-1.png"] == {"width": "120", "height": "200"}
    assert pages and (pages[0]["width"], pages[0]["height"]) == (120, 200)
    assert pages[0]["object_key"] == "parse-previews/job-preview/page-1.png"
    assert pages[0]["image_url"] == (
        "https://obs.example.com/parse-previews/job-preview/page-1.png?X-Amz-Expires=600"
    )

    # 对外投影：按 object_key 重签，且不把内部字段抛给调用方
    refreshed = preview.refresh_pages(pages, ttl_seconds=60)
    assert "object_key" not in refreshed[0]
    assert refreshed[0]["image_url"].endswith("?X-Amz-Expires=60")


async def test_build_pages_renders_only_the_eager_pages(monkeypatch) -> None:
    """65 页文档只预渲染 ``PARSE_PREVIEW_EAGER_PAGES`` 那几页，且不再回「仅返回前 N 页」告警。

    告警之所以该没：剩下的页由按需接口现场渲染，前 N 页只是首屏优化，不是能力上限。
    """
    fake = _FakeS3()
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_SCALE", 1.0)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_EAGER_PAGES", 10)
    monkeypatch.setattr(preview, "get_s3_client", lambda: fake)

    pages, page_warnings, page_error = await pipeline.build_pages("job-eager", _multipage_pdf(65))

    assert page_error is None
    assert page_warnings == []
    assert [page["page_no"] for page in pages] == list(range(1, 11))
    assert [key for key, _, _ in fake.uploads] == [
        f"parse-previews/job-eager/page-{no}.png" for no in range(1, 11)
    ]
    # 契约 ``result.pages`` 的形状不因预渲染收敛而变
    assert set(pages[0]) == {"page_no", "width", "height", "image_url", "object_key"}


async def test_build_pages_skips_rendering_when_eager_pages_is_zero(monkeypatch) -> None:
    """预渲染 0 页是合法配置：不发起渲染、不给页、也不告警。"""
    calls: list[int] = []
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_EAGER_PAGES", 0)
    monkeypatch.setattr(pipeline, "render_pdf_pages", lambda *_a, **_k: calls.append(1))

    pages, page_warnings, page_error = await pipeline.build_pages("job-zero", _multipage_pdf(3))

    assert calls == []
    assert pages == []
    assert page_warnings == []
    assert page_error is None


async def test_build_pages_reports_render_failure_without_changing_the_warning(monkeypatch) -> None:
    """渲染失败仍是非致命降级：告警与失败原因保持原样，由调用方记为降级。"""
    def _boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("pdfium 无法打开这份 PDF")

    monkeypatch.setattr(settings, "PARSE_PREVIEW_EAGER_PAGES", 10)
    monkeypatch.setattr(pipeline, "render_pdf_pages", _boom)

    pages, page_warnings, page_error = await pipeline.build_pages("job-render-fail", b"%PDF-1.4")

    assert pages == []
    assert page_warnings == ["PDF 页图渲染失败，未返回预览图。"]
    assert page_error is not None and page_error.startswith("PDF 页图渲染失败")


async def test_build_pages_reports_upload_failure_without_changing_the_warning(monkeypatch) -> None:
    """上传失败同样是降级：回一条「页图预览保存失败」，不影响任务成功。"""

    class _BoomS3(_FakeS3):
        def upload_bytes(self, *args: Any, **kwargs: Any) -> str:
            raise RuntimeError("桶写入被拒绝")

    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_EAGER_PAGES", 2)
    monkeypatch.setattr(preview, "get_s3_client", lambda: _BoomS3())

    pages, page_warnings, page_error = await pipeline.build_pages("job-upload-fail", _multipage_pdf(3))

    assert pages == []
    assert page_warnings == ["页图预览保存失败，未返回预览图。"]
    assert page_error is not None and page_error.startswith("页图上传对象存储失败")


def test_render_pdf_page_renders_only_the_requested_page() -> None:
    """按需单页与预渲染共用一条编码路径：页码、宽高来自实际位图，产物是可解码 PNG。"""
    rendered = render_pdf_page(_multipage_pdf(3), 2, scale=1.0)

    assert (rendered.page_no, rendered.width, rendered.height) == (2, 120, 200)
    assert rendered.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_render_pdf_page_names_the_document_size_when_out_of_range() -> None:
    """越界页码要能自愈：报错带上总页数，页面才能说清「共几页」。"""
    with pytest.raises(PdfPageOutOfRangeError) as exc:
        render_pdf_page(_multipage_pdf(3), 4, scale=1.0)

    assert "第 4 页" in str(exc.value) and "共 3 页" in str(exc.value)
    assert (exc.value.page_no, exc.value.total_pages) == (4, 3)


def test_page_image_row_reuses_an_existing_object_without_rendering(monkeypatch) -> None:
    """对象已存在：只重新预签名就返回，既不上传也不渲染（同一页不会有第二份图）。

    宽高从对象元数据读，所以这条快路径连归一化 PDF 都不需要下载。
    """
    fake = _FakeS3()
    fake.metadata["parse-previews/job-lazy/page-5.png"] = {"width": "120", "height": "200"}
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(preview, "get_s3_client", lambda: fake)

    row = preview.page_image_row("job-lazy", 5, ttl_seconds=600)

    assert row is not None
    assert row["page_no"] == 5
    assert (row["width"], row["height"]) == (120, 200)
    assert row["image_url"] == "https://obs.example.com/parse-previews/job-lazy/page-5.png?X-Amz-Expires=600"
    assert set(row) == {"page_no", "width", "height", "image_url"}, "对外只给四个字段，不漏 object_key"
    assert fake.uploads == []


def test_page_image_row_returns_none_when_object_is_absent(monkeypatch) -> None:
    """对象不存在时回报 ``None``，由调用方决定去渲染——不在这里猜页码越界与否。"""
    fake = _FakeS3()
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(preview, "get_s3_client", lambda: fake)

    assert preview.page_image_row("job-lazy", 51) is None


def test_page_image_row_gives_up_on_object_without_geometry(monkeypatch) -> None:
    """旧对象没留下宽高元数据：回报「不能直接回」，让调用方重渲染一次同键自愈。"""
    fake = _FakeS3()
    fake.metadata["parse-previews/job-legacy/page-3.png"] = {}
    monkeypatch.setattr(settings, "PARSE_PREVIEW_ENABLE", True)
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(preview, "get_s3_client", lambda: fake)

    assert preview.page_image_row("job-legacy", 3) is None
    assert fake.uploads == []


def test_store_page_image_writes_the_shared_object_key_with_geometry() -> None:
    """按需渲染写的是预渲染那套对象键，并把宽高留在对象元数据上。"""
    fake = _FakeS3()

    row = preview.store_page_image(
        "job-lazy", RenderedPage(page_no=51, width=120, height=200, data=b"png"), ttl_seconds=600, client=fake
    )

    assert [(key, content_type) for key, _, content_type in fake.uploads] == [
        ("parse-previews/job-lazy/page-51.png", "image/png")
    ]
    assert fake.metadata["parse-previews/job-lazy/page-51.png"] == {"width": "120", "height": "200"}
    assert row == {
        "page_no": 51,
        "width": 120,
        "height": 200,
        "image_url": "https://obs.example.com/parse-previews/job-lazy/page-51.png?X-Amz-Expires=600",
    }


def test_concurrent_lazy_requests_settle_on_one_object() -> None:
    """同一页被两个客户端同时请求：允许各渲染一次，但写同一个键、结果一致（后写覆盖）。"""
    fake = _FakeS3()

    rows = [
        preview.store_page_image(
            "job-race", RenderedPage(page_no=51, width=120, height=200, data=b"png"), ttl_seconds=60, client=fake
        )
        for _ in range(2)
    ]

    assert [key for key, _, _ in fake.uploads] == [
        "parse-previews/job-race/page-51.png",
        "parse-previews/job-race/page-51.png",
    ]
    assert rows[0] == rows[1]


async def test_archive_document_uploads_markdown_json_and_images() -> None:
    """MinerU 产物归档：md / 版面 JSON / 图片各归各位，图片名加序号前缀避免同名覆盖。"""
    from app.core.rag.parsers import ParsedDocument, ParsedImage
    from app.modules.kb.parse_job import artifacts as artifact_mod

    fake = _FakeS3()
    document = ParsedDocument(
        text="# 标题\n\n正文段落。",
        source="guide.pdf",
        suffix=".pdf",
        meta={"parser": "mineru", "mode": "precision"},
        page_map=[],
        content_list=[{"type": "text", "text": "正文段落。"}],
        images=[ParsedImage(name="images/ab12.png", data=b"png-1"), ParsedImage(name="tab.png", data=b"png-2")],
    )

    captured = await asyncio.to_thread(artifact_mod.archive_document, "job-art", document, client=fake)

    assert captured["markdown_key"] == "parse-artifacts/job-art/full.md"
    assert captured["content_list_key"] == "parse-artifacts/job-art/content_list.json"
    assert captured["image_keys"] == [
        "parse-artifacts/job-art/images/001-ab12.png",
        "parse-artifacts/job-art/images/002-tab.png",
    ]
    assert captured["image_count"] == 2
    assert captured["parser"] == "mineru"
    uploaded = [(key, data, content_type) for key, data, content_type in fake.uploads]
    assert [item[0] for item in uploaded] == [
        "parse-artifacts/job-art/full.md",
        "parse-artifacts/job-art/content_list.json",
        "parse-artifacts/job-art/images/001-ab12.png",
        "parse-artifacts/job-art/images/002-tab.png",
    ]
    assert uploaded[0][2] == "text/markdown; charset=utf-8"
    assert uploaded[1][2] == "application/json; charset=utf-8"
    assert uploaded[2][2] == "image/png"


async def test_archive_document_skips_empty_content_list() -> None:
    """flash 模式没有版面 JSON：不生成空的 content_list.json，也不伪造下载地址。"""
    from app.core.rag.parsers import ParsedDocument
    from app.modules.kb.parse_job import artifacts as artifact_mod

    fake = _FakeS3()
    document = ParsedDocument(
        text="纯文本正文。",
        source="note.txt",
        suffix=".txt",
        meta={"parser": "local-text"},
        page_map=[],
        content_list=[],
        images=[],
    )

    captured = await asyncio.to_thread(artifact_mod.archive_document, "job-flash", document, client=fake)
    assert captured["content_list_key"] is None
    assert captured["image_keys"] == []
    assert [key for key, _, _ in fake.uploads] == ["parse-artifacts/job-flash/full.md"]


async def test_presign_artifacts_returns_download_urls(monkeypatch) -> None:
    """产物投影：键→预签名 URL，图片逐张签发；对象存储未启用时整项返回 None。"""
    from app.modules.kb.parse_job import artifacts as artifact_mod

    fake = _FakeS3()
    monkeypatch.setattr(settings, "S3_ENABLE", True)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_TTL_SECONDS", 300)
    monkeypatch.setattr(artifact_mod, "get_s3_client", lambda: fake)
    captured = {
        "markdown_key": "parse-artifacts/job-x/full.md",
        "content_list_key": "parse-artifacts/job-x/content_list.json",
        "image_keys": ["parse-artifacts/job-x/images/001-a.png"],
        "image_count": 1,
        "parser": "mineru",
    }

    out = artifact_mod.presign_artifacts(captured)
    assert out is not None
    assert out["markdown_url"].endswith("?X-Amz-Expires=300")
    assert out["content_list_url"].endswith("?X-Amz-Expires=300")
    assert out["images"][0]["image_url"].endswith("?X-Amz-Expires=300")
    assert out["image_count"] == 1

    monkeypatch.setattr(settings, "S3_ENABLE", False)
    assert artifact_mod.presign_artifacts(captured) is None


def test_build_suggested_prefers_page_metadata() -> None:
    """建议元数据优先复用页面已填值，缺失时从正文标题兜底。"""
    suggested, doc_type = pipeline.build_suggested(
        {"title": "VPN 申请操作手册", "summary": "开通说明", "tags": ["VPN", " "], "doc_type": "SOP"},
        "# 正文标题\n\n正文内容",
        "guide.md",
    )
    assert doc_type == "SOP"
    assert suggested == {"title": "VPN 申请操作手册", "summary": "开通说明", "tags": ["VPN"]}


def test_faq_chunks_drops_unfinished_answers() -> None:
    """答案只写了半句话的条目直接丢弃（提示词约束失效时的兜底），不落成切片。"""
    chunks, skipped, out_of_range = faq_answer._faq_chunks(
        [
            {"question": "研究使用了哪些流域数据？", "answer": "研究使用了来自", "pages": [3]},
            {"question": "研究目的是什么？", "answer": "该研究旨在评估退耕还林对径流的影响。", "pages": [4]},
            {"question": "空答案", "answer": "   ", "pages": [5]},
        ],
        page_count=10,
    )
    assert [item["content"] for item in chunks] == ["该研究旨在评估退耕还林对径流的影响。"]
    assert [item["seq"] for item in chunks] == [1]
    assert [item["page_from"] for item in chunks] == [4]
    assert skipped == 2
    assert out_of_range == 0


def test_faq_chunks_takes_min_page_from_pages_array() -> None:
    """跨页问答取最小页（GSI 口径，不接受区间）；page_to 恒等于 page_from。"""
    chunks, skipped, out_of_range = faq_answer._faq_chunks(
        [{"question": "退耕还林的效果？", "answer": "径流量下降约三成。", "pages": [11, 32]}],
        page_count=64,
    )

    assert skipped == 0 and out_of_range == 0
    assert (chunks[0]["page_from"], chunks[0]["page_to"]) == (11, 11)


def test_faq_chunks_clamps_out_of_range_pages() -> None:
    """越界元素夹取到 1..N 并计数，取夹取后的最小值。"""
    chunks, _, out_of_range = faq_answer._faq_chunks(
        [{"question": "边界之外的页？", "answer": "答案正文完整。", "pages": [0, 99]}],
        page_count=64,
    )

    assert (chunks[0]["page_from"], chunks[0]["page_to"]) == (1, 1)
    assert out_of_range == 2


def test_faq_chunks_skips_entries_without_page() -> None:
    """pages 缺失 / 空 / 全非整数：该条跳过并计数，不影响其它条目。"""
    chunks, skipped, _ = faq_answer._faq_chunks(
        [
            {"question": "没有页码？", "answer": "答案正文完整。"},
            {"question": "页码为空？", "answer": "答案正文完整。", "pages": []},
            {"question": "页码不是整数？", "answer": "答案正文完整。", "pages": ["甲", None, 1.5]},
            {"question": "正常条目？", "answer": "答案正文完整。", "pages": [7]},
        ],
        page_count=10,
    )

    assert [item["heading"] for item in chunks] == ["正常条目？"]
    assert skipped == 3


def test_faq_chunks_feeds_unpaginated_documents_page_one() -> None:
    """无分页文档（page_count=0）：模型不给 pages 也记第 1 页，不能整份被跳过。

    正文里没有页标记可指认，模板又要求 pages 非空；若这里仍按「缺页码」丢条，
    txt/md 的 FAQ 会一条不剩并最终 502。
    """
    chunks, skipped, out_of_range = faq_answer._faq_chunks(
        [{"question": "纯文本的问题？", "answer": "答案正文完整。"}],
        page_count=0,
    )

    assert skipped == 0 and out_of_range == 0
    assert (chunks[0]["page_from"], chunks[0]["page_to"]) == (1, 1)


def test_file_size_limit_allows_the_documented_200mb(monkeypatch) -> None:
    """200MB 可受理、+1 字节按超限拒绝：上限与第三方解析服务的单文件上限对齐。"""
    monkeypatch.setattr(settings, "PARSE_MAX_FILE_BYTES", 200 * 1024 * 1024)

    pipeline.validate_file_request("big.md", 200 * 1024 * 1024)

    with pytest.raises(ParseFileTooLargeError):
        pipeline.validate_file_request("big.md", 200 * 1024 * 1024 + 1)


def test_document_limit_error_rejects_too_many_pages(monkeypatch) -> None:
    """超页数：拒绝话术带实际页数与拆分建议，不静默截断。"""
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_PAGES", 300)
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_CHARS", 500_000)

    message = pipeline.document_limit_error(pages=301, chars=1000)

    assert message is not None
    assert "301 页" in message and "拆分为多个解析任务" in message


def test_document_limit_error_rejects_too_many_chars(monkeypatch) -> None:
    """超字符：同样拒绝并给出拆分建议；页数未超时只看字符。"""
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_PAGES", 300)
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_CHARS", 500_000)

    message = pipeline.document_limit_error(pages=10, chars=500_001)

    assert message is not None
    assert "500001 字符" in message and "拆分为多个解析任务" in message


def test_document_limit_error_accepts_exactly_the_limits(monkeypatch) -> None:
    """上限本身是允许的（``≤`` 语义）；无分页信息的文档不计页数。"""
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_PAGES", 300)
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_CHARS", 500_000)

    assert pipeline.document_limit_error(pages=300, chars=500_000) is None
    assert pipeline.document_limit_error(pages=0, chars=10) is None


def test_mark_pages_marks_each_page_once_in_order() -> None:
    """每页只在页首块所在行的行首标一次；同页后续块不重复标。"""
    text = "# 标题\n\n第一页正文。\n\n第二页正文。"
    page_map = [("标题", 0), ("第一页正文。", 0), ("第二页正文。", 1)]

    marked, warnings = mark_pages(text, page_map)

    assert warnings == []
    assert marked.split("\n")[:6] == [
        "<<<PAGE 1>>>",
        "# 标题",
        "",
        "第一页正文。",
        "",
        "<<<PAGE 2>>>",
    ]


def test_mark_pages_reports_missing_page_without_guessing() -> None:
    """某页首块找不到：只缺这一页的标注并告警，其余页照常，不沿用上一页。"""
    text = "# 标题\n\n第二页正文。"
    page_map = [("对不上的第一页块", 0), ("第二页正文。", 1)]

    marked, warnings = mark_pages(text, page_map)

    assert "<<<PAGE 1>>>" not in marked
    assert "<<<PAGE 2>>>" in marked
    assert len(warnings) == 1 and "第 1 页" in warnings[0]


def test_mark_pages_ignores_page_number_probe_and_keeps_later_pages() -> None:
    """首块只是页码（MinerU 版面顺序把页脚排在前）时，不能拿它探路。

    真实症状：页码块在正文里对不上唯一位置，``str.find`` 命中后面随便一个数字并把
    单调游标推远，本页与后续页跟着「找不到」，切片页码收敛到同一页。
    """
    text = "第一页正文。\n\n第二页正文。\n\n第 20 项。"
    page_map = [("第一页正文。", 0), ("2", 1), ("第二页正文。", 1)]

    marked, warnings = mark_pages(text, page_map)

    # 标记必须落在本页真正的正文行首，而不是被页码 "2" 带到后面那个 "20" 上
    assert marked.split("\n") == [
        "<<<PAGE 1>>>",
        "第一页正文。",
        "",
        "<<<PAGE 2>>>",
        "第二页正文。",
        "",
        "第 20 项。",
    ]
    assert warnings == []


def test_mark_pages_reports_page_with_only_a_page_number() -> None:
    """整页只有页码块（真实文档里确实存在）：该页跳过标注并告警，后面页照常。"""
    text = "第一页正文。\n\n第三页正文。"
    page_map = [("第一页正文。", 0), ("2", 1), ("第三页正文。", 2)]

    marked, warnings = mark_pages(text, page_map)

    assert "<<<PAGE 2>>>" not in marked
    assert "<<<PAGE 3>>>" in marked
    assert len(warnings) == 1 and "第 2 页" in warnings[0]


def test_mark_pages_falls_back_to_next_block_when_first_is_unmatched() -> None:
    """页首块在正文里被重排（表格/页眉差异）时，退到本页下一个能对上的块，而不是整页放弃。"""
    text = "第二页正文开头。\n\n第二页结尾。\n\n第三页正文。"
    page_map = [("<table>对不上的排版块</table>", 1), ("第二页结尾。", 1), ("第三页正文。", 2)]

    marked, warnings = mark_pages(text, page_map)

    assert "<<<PAGE 2>>>" in marked
    assert "<<<PAGE 2>>>\n第二页结尾。" in marked  # 标记落在真正命中的那一行行首
    assert "<<<PAGE 3>>>" in marked
    assert warnings == []


def test_mark_pages_consumes_repeated_header_page_by_page() -> None:
    """每页顶部同一行页眉：游标消费到匹配末尾，页眉按出现顺序分给第 1、2、3 页。

    真实症状（UAT 文档任务 f9be98e9）：游标停在匹配起点，同一段页眉被相邻两页各匹配
    一次，两个标记挤在同一行首，第二页的正文整体落进「第三页」，第二页没有独立切片。
    """
    lines = [
        "统一页眉：服务申请操作手册",
        "第一章 申请入口。",
        "",
        "统一页眉：服务申请操作手册",
        "第二章 审批流程。",
        "",
        "统一页眉：服务申请操作手册",
        "第三章 账号开通。",
    ]
    page_map = [
        (lines[0], 0),
        (lines[1], 0),
        (lines[3], 1),
        (lines[4], 1),
        (lines[6], 2),
        (lines[7], 2),
    ]

    marked, warnings = mark_pages("\n".join(lines), page_map)

    assert warnings == []
    assert marked.split("\n") == [
        "<<<PAGE 1>>>",
        "统一页眉：服务申请操作手册",
        "第一章 申请入口。",
        "",
        "<<<PAGE 2>>>",
        "统一页眉：服务申请操作手册",
        "第二章 审批流程。",
        "",
        "<<<PAGE 3>>>",
        "统一页眉：服务申请操作手册",
        "第三章 账号开通。",
    ]
    # 每页恰好一个标记
    assert PAGE_MARKER_RE.findall(marked) == ["1", "2", "3"]
    # 第二页不再把正文丢给第三页：三页都能各自起头切出片
    rows = pipeline.build_result_chunks(
        [_piece(index, block) for index, block in enumerate(marked.split("\n\n"))],
        enabled=True,
    )
    assert [row["page_from"] for row in rows] == [1, 2, 3]


def test_mark_pages_does_not_stack_markers_when_the_header_appears_mid_page() -> None:
    """同一行文字既在页首又在页中出现：每页仍只有一个标记，且不叠在同一行首。

    探针命中即消费到末尾，不要求「命中处就是真正的页首」——页中被引用的那一段会被后一
    页的第一处命中拿走，这是前缀匹配的已知边界（ADR-0010）。本用例守的是产物形状：标记
    各占一行，中间必然隔着正文，不会像修复前那样三页挤在同一个行首。
    """
    lines = [
        "统一页眉",
        "正文里把页眉又抄了一遍：统一页眉",
        "",
        "统一页眉",
        "第二章 审批流程。",
        "",
        "统一页眉",
        "第三章 账号开通。",
    ]
    page_map = [(lines[0], 0), (lines[3], 1), (lines[6], 2)]

    marked, warnings = mark_pages("\n".join(lines), page_map)

    assert warnings == []
    assert PAGE_MARKER_RE.findall(marked) == ["1", "2", "3"]
    markers = list(PAGE_MARKER_RE.finditer(marked))
    for first, second in zip(markers, markers[1:]):
        # 相邻两个标记之间必须隔着真实正文（叠在同一行首时这里只剩一个换行）
        assert marked[first.end() : second.start()].strip()


def test_mark_pages_reports_missing_page_while_later_headers_stay_aligned() -> None:
    """重复页眉之间缺了一页正文：该页告警跳过，后面的页照常吃到自己那一份页眉。"""
    lines = [
        "统一页眉",
        "第一章 申请入口。",
        "",
        "统一页眉",
        "第三章 账号开通。",
    ]
    page_map = [
        (lines[0], 0),
        (lines[1], 0),
        ("对不上的第二页扫描件块", 1),
        (lines[3], 2),
        (lines[4], 2),
    ]

    marked, warnings = mark_pages("\n".join(lines), page_map)

    assert "<<<PAGE 2>>>" not in marked
    assert marked.split("\n") == [
        "<<<PAGE 1>>>",
        "统一页眉",
        "第一章 申请入口。",
        "",
        "<<<PAGE 3>>>",
        "统一页眉",
        "第三章 账号开通。",
    ]
    assert len(warnings) == 1 and "第 2 页" in warnings[0]


def test_mark_pages_is_idempotent_and_noop_without_page_map() -> None:
    """已标注的正文重跑不叠标记；没有版面块的文档不插任何标记。"""
    marked, _ = mark_pages("# 标题\n\n正文。", [("标题", 0)])
    again, warnings = mark_pages(marked, [("标题", 0)])
    assert again == marked and warnings == []

    repeated = "\n".join(["统一页眉", "第一章。", "", "统一页眉", "第二章。"])
    marked, _ = mark_pages(repeated, [("统一页眉", 0), ("统一页眉", 1)])
    again, warnings = mark_pages(marked, [("统一页眉", 0), ("统一页眉", 1)])
    assert again == marked and warnings == []

    plain, plain_warnings = mark_pages("# 标题\n\n正文。", [])
    assert plain == "# 标题\n\n正文。" and plain_warnings == []


def test_strip_markers_removes_scaffolding_and_returns_pages() -> None:
    """剥离后正文不含标记、不留多余空行，页号按出现顺序返回。"""
    cleaned, pages = strip_markers("<<<PAGE 3>>>\n正文 A\n\n<<<PAGE 5>>>\n正文 B")

    assert cleaned == "正文 A\n\n正文 B"
    assert pages == [3, 5]


def _piece(index: int, content: str) -> TextChunk:
    """构造一个最小分片：只带序号与正文，够投影用。"""
    return TextChunk(index=index, content=content)


def test_build_result_chunks_reads_pages_from_markers() -> None:
    """片首即标记取该页号；片内无标记沿用前一片；正文剥离标记。"""
    pieces = [
        _piece(0, "<<<PAGE 2>>>\n跨页开始，终于第 3 页。"),
        _piece(1, "承接上一页的正文。"),
        _piece(2, "<<<PAGE 7>>>\n新的页。"),
    ]

    rows = pipeline.build_result_chunks(pieces, enabled=True)

    assert [(row["page_from"], row["page_to"]) for row in rows] == [(2, 2), (2, 2), (7, 7)]
    assert all("<<<PAGE" not in row["content"] for row in rows)
    assert [row["seq"] for row in rows] == [1, 2, 3]


def test_build_result_chunks_advances_the_cursor_past_cross_page_pieces() -> None:
    """跨页分片不拓宽 page_to，但游标按片内末个标记推进，后续分片接得上。

    真实症状：切块边界与页边界无关，一个分片常常从页中起头、又跨进下一页。若投影只看
    片首标记，片内标记被丢掉、游标再也不前进，整批切片收敛到同一页。
    """
    pieces = [
        _piece(0, "<<<PAGE 2>>>\n页 2 的前半。"),
        _piece(1, "页 2 的后半。\n<<<PAGE 3>>>\n页 3 的前半。"),
        _piece(2, "页 3 的后半。"),
        _piece(3, "<<<PAGE 9>>>\n新的一页。"),
    ]

    rows = pipeline.build_result_chunks(pieces, enabled=True)

    assert [(row["page_from"], row["page_to"]) for row in rows] == [
        (2, 2),
        (2, 2),
        (3, 3),
        (9, 9),
    ]
    assert all("<<<PAGE" not in row["content"] for row in rows)


def test_build_result_chunks_keeps_the_start_page_for_cross_page_pieces() -> None:
    """跨页分片按起始页引用：page_from 沿用前一片的末页，page_to 恒等于 page_from。

    片首没有标记时，``page_from`` 必须沿用前一片读到的末页（= 本片起始页），否则整条
    链路的页码都会晚一页；``page_to`` 按 ADR-0010 只做冗余字段，不记片内末个标记。
    """
    pieces = [
        _piece(0, "<<<PAGE 2>>>\n页 2 的前半。"),
        _piece(1, "页 2 的后半。\n<<<PAGE 3>>>\n页 3 的前半。"),
        _piece(2, "<<<PAGE 3>>>\n页 3 从页首开始的分片。"),
    ]

    rows = pipeline.build_result_chunks(pieces, enabled=True)

    assert [(row["page_from"], row["page_to"]) for row in rows] == [(2, 2), (2, 2), (3, 3)]
    assert all("<<<PAGE" not in row["content"] for row in rows)


def test_build_result_chunks_defaults_to_page_one_without_markers() -> None:
    """无分页文档（全文无标记）页码恒为 1，且不再有「省略页码」的分支。"""
    chunk = split_text("纯文本正文。", chunk_size=settings.PARSE_CHUNK_SIZE, overlap=0)[0]
    rows = pipeline.build_result_chunks([chunk], enabled=True)

    assert rows == [
        {
            "seq": 1,
            "content": "纯文本正文。",
            "source_type": "text",
            "page_from": 1,
            "page_to": 1,
            # 解析结果透传切片的 token 观测值（#02 契约模型忽略该多余键，不改变出参形状）
            "token_count": count_tokens("纯文本正文。"),
        }
    ]


def test_build_result_chunks_drops_marker_only_pieces() -> None:
    """页标记紧挨结构块起头时切出的纯标记分片剥离后为空，不得占一条空切片。

    真实症状（UAT 文档任务 99cfb899）：第 1 页以 ``<<<PAGE 1>>>`` + Markdown 标题起头，
    标题强制开启新粗块，标记行被单独装成一个分片；它是首片、无法并回前一片，
    剥离标记后 content 为空，产物第 1 页出现一条空切片。
    """
    marked = "<<<PAGE 1>>>\n# 标题\n\n正文。\n\n<<<PAGE 2>>>\n## 第二节\n\n第二节正文。"
    pieces = split_text(marked, chunk_size=800, overlap=120, min_chars=120)

    rows = pipeline.build_result_chunks(pieces, enabled=True)

    assert all(row["content"].strip() for row in rows)
    assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))
    assert [row["page_from"] for row in rows] == [1, 2]


def test_build_result_chunks_cursor_advances_past_dropped_marker_piece() -> None:
    """中间页的纯标记分片被丢弃时，页码游标仍按标记推进，后一片接上正确页码。"""
    pieces = [
        _piece(0, "<<<PAGE 4>>>\n页 4 正文。"),
        _piece(1, "<<<PAGE 5>>>"),
        _piece(2, "页 5 正文。"),
    ]

    rows = pipeline.build_result_chunks(pieces, enabled=True)

    assert [(row["seq"], row["page_from"]) for row in rows] == [(1, 4), (2, 5)]
    assert all(row["content"].strip() for row in rows)


def _stub_scenes(monkeypatch: pytest.MonkeyPatch, *keys: str) -> None:
    """把场景取用换成固定资产：解析用例只验编排与产物，不依赖集成库补过场景行。

    骨架正文用可识别的短标记，方便断言「业务约束在前、骨架在后」也确实发生了。
    """

    assets = {
        key: SceneAssets(
            key=key,
            purpose=SCENES[key].purpose,
            graph=SCENES[key].graph,
            template=RenderedPrompt(name=f"{key}_bone", version=1, text=f"{key} 骨架"),
            profile=build_profile(SCENES[key].purpose, key="default", model="default"),
            model_key="default",
        )
        for key in keys
    }

    class _Runtime:
        async def scene(self, scene_key: str) -> SceneAssets:
            return assets[scene_key]

    monkeypatch.setattr(runner_module, "get_agent_runtime", lambda: _Runtime())


def _stub_chat_model(
    monkeypatch: pytest.MonkeyPatch,
    *,
    answer: str = "[]",
    suggest_answer: str | None = None,
    delay: float = 0.0,
    seen: list[str] | None = None,
    finish_reason: str | None = None,
) -> None:
    """把「按档案取模型」换成固定回答的桩：FAQ 提取只验编排，不连真模型。

    一次任务里 FAQ 与建议元数据走同一个客户端，``suggest_answer`` 按档案用途分流——
    否则建议元数据会拿到 FAQ 的数组，白跑一条降级 warning。``finish_reason`` 用于复现
    「撞上输出上限被截断」这一路（只在模型真的返回元数据时才有值）。
    """

    class _StubModel:
        def __init__(self, reply: str) -> None:
            self.reply = reply

        async def ainvoke(self, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202 - 打桩
            if seen is not None:
                seen.append(str(messages[0].content))
            if delay:
                await asyncio.sleep(delay)
            metadata = {"finish_reason": finish_reason} if finish_reason else {}
            return AIMessage(content=self.reply, response_metadata=metadata)

    def _chat_model(self, profile, **kw):  # noqa: ANN001, ANN003, ANN202 - 打桩
        if suggest_answer is not None and profile.purpose == PURPOSE_PARSE_SUGGESTED:
            return _StubModel(suggest_answer)
        return _StubModel(answer)

    monkeypatch.setattr("app.core.clients.llm.LlmClient.chat_model", _chat_model)


async def test_faq_extraction_times_out(monkeypatch) -> None:
    """FAQ 提取必须有整体预算：模型迟迟不返回时落成超时异常，不能永远停在 35%。"""
    from app.core.agents import PURPOSE_PARSE_FAQ
    from app.core.exceptions import CustomException

    _stub_chat_model(monkeypatch, delay=5)
    # 先建档案（timeout=300），再改配置：若实现读的是档案快照，这里就不会超时
    profile = build_profile(PURPOSE_PARSE_FAQ, key="default", model="default")
    monkeypatch.setattr(settings, "PARSE_FAQ_TIMEOUT", 0.05)

    with pytest.raises(CustomException) as exc_info:
        await faq_answer.build_faq_chunks(
            "文档正文",
            prompt_text="从文档中提取 FAQ。",
            bone="FAQ 提取骨架",
            profile=profile,
            language="zh-CN",
            page_count=0,
        )
    assert "超时" in exc_info.value.msg


def test_faq_budget_comes_from_the_purpose_not_the_row() -> None:
    """行上的 timeout=60 是客户端读超时，不能缩短单段整体预算（用途预算 300 秒）。"""
    from app.core.agents import PURPOSE_PARSE_FAQ

    profile = build_profile(
        PURPOSE_PARSE_FAQ, key="default", model="default", model_defaults={"timeout": 60, "max_tokens": 4096}
    )

    assert profile.timeout == 300.0
    assert profile.params["timeout"] == 60, "行值仍进构造参数（客户端读超时）"


def test_faq_segment_budget_defaults_to_20000() -> None:
    """段大小管输入：默认 20000，与输出上限解耦（模型变强不等于该塞更多正文）。"""
    assert settings.PARSE_FAQ_MAX_CHARS == 20000


@pytest.mark.parametrize("answer", ['[{"question": "问题", "answer": "答案写到一半被截', ""])
async def test_faq_extraction_reports_output_truncation(monkeypatch, answer: str) -> None:
    """撞上输出上限时说「截断」，不要冒充「非法 JSON」或「空内容」。

    真实症状（模型行 max_tokens=1500）：长段落的输出要么停在 JSON 中途（旧文案「FAQ
    提取结果不是合法的 JSON 数组」），要么思考就吃光预算、正文一个字没有（旧文案「LLM
    服务 返回空内容」）——两种都把排障引向提示词与模型本身，而真正要改的是输出预算。
    """
    from app.core.agents import PURPOSE_PARSE_FAQ
    from app.modules.kb.parse_job.faq_answer import FaqOutputTruncated

    _stub_chat_model(monkeypatch, answer=answer, finish_reason="length")

    with pytest.raises(FaqOutputTruncated) as exc_info:
        await faq_answer.build_faq_chunks(
            "文档正文",
            prompt_text="从文档中提取 FAQ。",
            bone="FAQ 提取骨架",
            profile=build_profile(
                PURPOSE_PARSE_FAQ, key="default", model="default", model_defaults={"max_tokens": 1500}
            ),
            language="zh-CN",
            page_count=0,
        )

    assert "截断" in exc_info.value.msg
    assert "1500" in exc_info.value.msg, "当前 max_tokens 必须印出来"
    assert "default" in exc_info.value.msg, "必须指出是哪条模型行"
    assert "20000" in exc_info.value.msg, "段预算要一起给出"
    assert "patch_model_config_no_env.sql" not in exc_info.value.msg, "不再指向运维 SQL"


async def test_faq_extraction_still_reports_empty_answer_after_a_normal_stop(monkeypatch) -> None:
    """正常结束（stop）却是空正文时仍按「返回空内容」报：别把真空回答也说成截断。"""
    from app.core.agents import PURPOSE_PARSE_FAQ
    from app.core.exceptions import CustomException

    _stub_chat_model(monkeypatch, answer="")

    with pytest.raises(CustomException) as exc_info:
        await faq_answer.build_faq_chunks(
            "文档正文",
            prompt_text="从文档中提取 FAQ。",
            bone="FAQ 提取骨架",
            profile=build_profile(PURPOSE_PARSE_FAQ, key="default", model="default"),
            language="zh-CN",
            page_count=0,
        )
    assert not isinstance(exc_info.value, faq_answer.FaqOutputTruncated)
    assert "空内容" in exc_info.value.msg


@requires_db
@pytest.mark.parametrize("model_key", ["default", "gpt-4o-legacy"])
async def test_faq_parse_uses_prompt_and_returns_questions(monkeypatch, model_key: str) -> None:
    """FAQ 分支：业务约束 + 骨架一起进 system，question 落 heading、answer 落 content。

    ``model_key`` 已废弃（ADR-0009）：非 default 取值只留 info 日志，不查模型表、不改选型。
    """
    seen: list[str] = []
    _stub_scenes(monkeypatch, "parse-faq", "parse-suggest")
    _stub_chat_model(
        monkeypatch,
        answer=(
            '[{"question": "如何申请 VPN？", "answer": "在服务台提交 VPN 申请，由负责人审核后开通账号。",'
            ' "pages": [1]}]'
        ),
        suggest_answer='{"title": "VPN 申请操作手册", "summary": "开通说明", "tags": ["VPN"], "doc_type": "Runbook"}',
        seen=seen,
    )
    prompt_text = "从文档中提取常见问题及对应答案，答案必须有原文依据。"

    job_id = f"parse-{uuid.uuid4().hex[:12]}"
    try:
        with FileServer() as server:
            body = _parse_payload(
                job_id,
                server.url,
                resource_type="faq",
                prompt_text=prompt_text,
                model_key=model_key,
            )
            created = await call(
                "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
            )
            assert created.status_code == 202

            detail = await call(
                "GET", f"/v1/parse/jobs/{job_id}", headers=_signed_headers("GET", f"/v1/parse/jobs/{job_id}")
            )
            payload = detail.json()
            assert payload["status"] == "succeeded"
            chunk = payload["result"]["chunks"][0]
            assert chunk["heading"] == "如何申请 VPN？"
            assert "服务台" in chunk["content"]
            # .md 无分页信息：模型回报的页码不可校验，统一记第 1 页
            assert (chunk["page_from"], chunk["page_to"]) == (1, 1)

            system = seen[0]
            assert prompt_text in system, "契约 prompt_text 仍是业务约束"
            assert "parse-faq 骨架" in system, "骨架取自模板发布版"
            assert system.index(prompt_text) < system.index("parse-faq 骨架"), "业务约束在前、骨架在后"
    finally:
        await _cleanup_parse_job(job_id)


@requires_db
async def test_parse_failure_is_task_result(monkeypatch) -> None:
    """解析失败属于任务结果：``#02`` 仍返回 HTTP 200，并带 error_code/error_message。"""
    from app.core.exceptions import CustomException

    async def boom(*args, **kwargs):
        raise CustomException(msg="解析器不可用。", status_code=500)

    monkeypatch.setattr(pipeline, "parse_and_chunk", boom)

    job_id = f"parse-{uuid.uuid4().hex[:12]}"
    try:
        with FileServer() as server:
            body = _parse_payload(job_id, server.url)
            created = await call(
                "POST", "/v1/parse/jobs", body=body, headers=_signed_headers("POST", "/v1/parse/jobs", body=body)
            )
            assert created.status_code == 202

            detail = await call(
                "GET", f"/v1/parse/jobs/{job_id}", headers=_signed_headers("GET", f"/v1/parse/jobs/{job_id}")
            )
            assert detail.status_code == 200
            payload = detail.json()
            assert payload["status"] == "failed"
            assert payload["error_code"] == contract_errors.PARSE_FAILED
            assert payload["error_message"] == "解析器不可用。"
    finally:
        await _cleanup_parse_job(job_id)


@requires_db
async def test_parse_result_persists_pages_and_suggested_doc_type() -> None:
    """成功产物把 pages 与 suggested_doc_type 一并落库，并能从 #02 快照读回。"""
    job_id = f"parse-{uuid.uuid4().hex[:12]}"
    try:
        service = pipeline.PARSE_JOB_SERVICE
        await service.create_job(job_id=job_id, resource_type="document", file_meta={"file_name": "guide.pdf"})
        await service.complete(
            job_id,
            chunks=[{"seq": 1, "content": "正文", "source_type": "text"}],
            pages=[
                {
                    "page_no": 1,
                    "width": 240,
                    "height": 400,
                    "image_url": "https://obs.example.com/parse-previews/job/page-1.png?X-Amz-Signature=x",
                }
            ],
            suggested={"title": "VPN 手册", "tags": ["VPN"]},
            suggested_doc_type="SOP",
            warnings=["仅返回前 1 页预览图。"],
            content_hash="hash",
        )
        snapshot = await service.get_snapshot(job_id)
        assert snapshot is not None
        assert snapshot.status == "succeeded"
        assert snapshot.pages == [
            {
                "page_no": 1,
                "width": 240,
                "height": 400,
                "image_url": "https://obs.example.com/parse-previews/job/page-1.png?X-Amz-Signature=x",
            }
        ]
        assert snapshot.suggested_doc_type == "SOP"
        assert snapshot.warnings == ["仅返回前 1 页预览图。"]
    finally:
        await _cleanup_parse_job(job_id)
