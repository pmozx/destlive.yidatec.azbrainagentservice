"""发布态原文预览（/kb/documents/{id}/preview）：回退链、授权与 Range。

验收断言：

1. 归档 PDF 优先：支持 ``Range`` 返回 206，整份请求回 200；
2. 归档缺失时回退解析产物的归一化 PDF（版本行 ``metadata.parse_job_id`` 强指针）；
3. 归一化 PDF 也没有时回退原件：契约写入的 ``file_url`` 直接 307 重定向；
4. 未授权与不存在同一出口（404），全部回退落空也是 404。
"""

from uuid import uuid4

import pytest
from sqlalchemy import delete, update

from app.core.database import async_session_factory
from app.modules.kb.document_preview import service as preview_service
from app.modules.kb.document_preview.paths import publication_pdf_key, publication_preview_path
from app.modules.kb.parse_job.admin_service import KbParseJobAdminService
from app.modules.kb.parse_job.model import KbParseJobModel
from app.modules.kb.parse_result.model import KbParseResultModel
from app.modules.kb.revision.model import KbRevisionModel

from tests.modules.kb.search_support import USER_ID, cleanup, entry, ready, team
from tests.support import call, requires_db

PDF = b"%PDF-1.7 preview-bytes"
CONTENT = "在服务台提交 vpn 申请，由负责人开通账号。"


def _path(publication_id: str, *, user_id: int = USER_ID) -> str:
    return f"/api/v1/kb/documents/{publication_id}/preview?user_id={user_id}"


async def _entry() -> tuple[int, str, str]:
    team_id, group_code = await team(members=[USER_ID])
    publication_id, record_id = await entry(
        team=group_code,
        chunks=[{"seq": 1, "heading": "开通流程", "content": CONTENT}],
    )
    return team_id, publication_id, record_id


def test_publication_preview_path_is_relative_api_path() -> None:
    """引用条目里的路径是相对 API 前缀的：调用方补自己的前缀，不写死 /api/v1。"""
    assert publication_preview_path("pub-1", 3) == "/kb/documents/pub-1/preview?page=3"
    assert (
        publication_preview_path("pub-1", 3, 100)
        == "/kb/documents/pub-1/preview?page=3&revision=100"
    )


@requires_db
async def test_preview_fixes_requested_revision_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    """带 revision 时固定读取该历史版本的归档 PDF，不回落当前版本。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    keys: list[str] = []

    def fake_exists(key: str) -> bool:
        keys.append(key)
        return key == publication_pdf_key(publication_id, 100)

    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: True)
    monkeypatch.setattr(preview_service, "publication_pdf_exists", fake_exists)
    monkeypatch.setattr(preview_service, "load_publication_pdf", lambda key: PDF)
    try:
        response = await call("GET", _path(publication_id) + "&revision=100")
        assert response.status_code == 200, response.text
        assert response.content == PDF
        assert keys == [publication_pdf_key(publication_id, 100)]
    finally:
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_serves_archived_pdf_with_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """归档 PDF 命中即返回；``Range`` 只切请求区间，整份请求仍是 200。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: True)
    monkeypatch.setattr(preview_service, "publication_pdf_exists", lambda key: True)
    monkeypatch.setattr(preview_service, "load_publication_pdf", lambda key: PDF)

    async def forbidden_load(self, job_id: str, attempt: int | None = None) -> bytes:  # noqa: ANN001
        raise AssertionError("归档命中时不应再查解析产物")

    monkeypatch.setattr(KbParseJobAdminService, "load_preprocess_pdf", forbidden_load)
    try:
        ranged = await call("GET", _path(publication_id), headers={"Range": "bytes=0-3"})
        assert ranged.status_code == 206, ranged.text
        assert ranged.content == PDF[:4]
        assert ranged.headers["Content-Range"] == f"bytes 0-3/{len(PDF)}"

        full = await call("GET", _path(publication_id))
        assert full.status_code == 200, full.text
        assert full.content == PDF
        assert full.headers["Content-Type"].startswith("application/pdf")
    finally:
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_rejects_unauthorized_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """未授权与不存在同一个 404：不泄漏他人文档是否存在。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: False)
    try:
        denied = await call("GET", _path(publication_id, user_id=USER_ID + 1))
        assert denied.status_code == 404, denied.text

        missing = await call("GET", _path(f"pub-missing-{uuid4().hex[:8]}"))
        assert missing.status_code == 404, missing.text
    finally:
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_falls_back_to_parse_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    """归档缺失：版本行的 ``metadata.parse_job_id`` 指向解析产物，回退读取归一化 PDF。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: False)
    async with async_session_factory() as session, session.begin():
        await session.execute(
            update(KbRevisionModel)
            .where(
                KbRevisionModel.publication_id == publication_id,
                KbRevisionModel.revision == 101,
            )
            .values(metadata_={"parse_job_id": "job-preview"})
        )

    async def fake_load(self, job_id: str, attempt: int | None = None) -> bytes:  # noqa: ANN001
        assert job_id == "job-preview"
        return PDF

    monkeypatch.setattr(KbParseJobAdminService, "load_preprocess_pdf", fake_load)
    try:
        response = await call("GET", _path(publication_id))
        assert response.status_code == 200, response.text
        assert response.content == PDF
    finally:
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_prefers_result_back_pointer_over_revision_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反向指针（parse_result.publication_id）先于版本行 metadata 命中。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: False)
    async with async_session_factory() as session, session.begin():
        await session.execute(
            update(KbRevisionModel)
            .where(
                KbRevisionModel.publication_id == publication_id,
                KbRevisionModel.revision == 101,
            )
            .values(metadata_={"parse_job_id": "job-from-metadata"})
        )
        session.add(
            KbParseResultModel(
                job_id="job-from-result",
                chunks=[],
                pages=[],
                warnings=[],
                content_hash="0" * 64,
                publication_id=publication_id,
            )
        )

    async def fake_load(self, job_id: str, attempt: int | None = None) -> bytes:  # noqa: ANN001
        assert job_id == "job-from-result"
        return PDF

    monkeypatch.setattr(KbParseJobAdminService, "load_preprocess_pdf", fake_load)
    try:
        response = await call("GET", _path(publication_id))
        assert response.status_code == 200, response.text
        assert response.content == PDF
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(delete(KbParseResultModel).where(KbParseResultModel.job_id == "job-from-result"))
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_returns_non_pdf_original_as_attachment(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 PDF 回退管理台上传的原件：按文件名猜 MIME，附件下载而不是内联。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: True)
    monkeypatch.setattr(preview_service, "publication_pdf_exists", lambda key: False)
    job_id = f"job-{uuid4().hex[:12]}"
    async with async_session_factory() as session, session.begin():
        session.add(
            KbParseJobModel(
                uuid=job_id,
                resource_type="document",
                file_meta={"doc_id": f"doc-{publication_id}", "object_key": "parse-sources/x/manual.txt", "file_name": "manual.txt"},
                status="succeeded",
            )
        )
    monkeypatch.setattr(preview_service, "source_object_exists", lambda key: True)
    monkeypatch.setattr(preview_service, "load_source_object", lambda key: b"plain text source")
    try:
        response = await call("GET", _path(publication_id))
        assert response.status_code == 200, response.text
        assert response.content == b"plain text source"
        assert response.headers["Content-Type"].startswith("text/plain")
        assert response.headers["Content-Disposition"].startswith("attachment")
        assert "manual.txt" in response.headers["Content-Disposition"]
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(delete(KbParseJobModel).where(KbParseJobModel.uuid == job_id))
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_redirects_to_original_when_pdf_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """归一化 PDF 与归档都没有：按 ``file_meta.doc_id`` 找到任务，回原件的 ``file_url``。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: False)
    job_id = f"job-{uuid4().hex[:12]}"
    async with async_session_factory() as session, session.begin():
        session.add(
            KbParseJobModel(
                uuid=job_id,
                resource_type="document",
                file_meta={"doc_id": f"doc-{publication_id}", "file_url": "https://example.com/source.docx"},
                status="succeeded",
            )
        )
    try:
        response = await call("GET", _path(publication_id))
        assert response.status_code == 307, response.text
        assert response.headers["location"] == "https://example.com/source.docx"
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(delete(KbParseJobModel).where(KbParseJobModel.uuid == job_id))
        await cleanup([publication_id], [team_id])


@requires_db
async def test_preview_404_when_no_artifact_and_no_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """归档、产物、原件全部落空：404，而不是回一个空 PDF。"""
    await ready()
    team_id, publication_id, _ = await _entry()
    monkeypatch.setattr(preview_service, "publication_archive_available", lambda: False)
    try:
        response = await call("GET", _path(publication_id))
        assert response.status_code == 404, response.text
    finally:
        await cleanup([publication_id], [team_id])
