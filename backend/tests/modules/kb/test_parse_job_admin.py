"""管理端自助解析提交（``POST /api/v1/kb/parse-jobs/upload``）与产物切片编辑。

与契约 #01 的差别只在文件来源（multipart 上传 vs ``file_url``），所以这里验三件事：

1. 空文件 / 后缀白名单 / 大小上限都在**受理之前**归口成 400 / 413，不产生任务行；
2. 受理回执带 job_id，后台任务跑完后详情能看到解析产物；
3. ``file_meta`` 记录提交来源与解析选项（``submitted_by=admin``），便于与契约链路区分追溯。

切片编辑（``PUT /update-chunk/{job_id}``）另验两件事：只动 ``seq`` 命中的那一条（打 ``edited`` 标记），
且**不重算** ``content_hash``；seq 不存在与任务不存在都是 404。

写入知识平台（``POST /publish/{job_id}``）是契约 03.1 的管理端等价入口：验「切片原样入库」
（条数、顺序、人工修订都不能被重切分改掉）与「同一产物只能写一次」（二次提交 409）。

按需页图（``GET /parse-jobs/{job_id}/pages/{page_no}``）另验四个入参口径：已有对象不重渲染、
没有对象才从归档 PDF 渲染那一页、页码越界与能力关闭都是可读 4xx 而不是 500。
"""

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, update

from app import create_app
from app.config.setting import settings
from app.core.database import async_session_factory
from app.core.exceptions import CustomException
from app.core.rag.page_render import PdfPageOutOfRangeError, RenderedPage
from app.core.table_bootstrap import ensure_pgvector_extension
from app.modules.kb.bootstrap import ensure_tables
from app.modules.kb.chunk.model import KbChunkModel
from app.modules.kb.parse_job import admin_service as admin_service_module
from app.modules.kb.parse_job.admin_service import KbParseJobAdminService
from app.modules.kb.parse_job.model import KbParseJobModel
from app.modules.kb.parse_job.pipeline import PARSE_JOB_SERVICE
from app.modules.kb.parse_job.step import KbParseStepModel
from app.modules.kb.parse_result.model import KbParseResultModel
from app.modules.kb.publication.crud import KbPublicationCRUD

from tests.support import call, requires_db

UPLOAD_PATH = "/api/v1/kb/parse-jobs/upload"
UPDATE_CHUNK_PATH = "/api/v1/kb/parse-jobs/update-chunk/{job_id}"
PUBLISH_PATH = "/api/v1/kb/parse-jobs/publish/{job_id}"
STEPS_PATH = "/api/v1/kb/parse-jobs/steps/{job_id}"
PREVIEW_PATH = "/api/v1/kb/parse-jobs/preprocess/{job_id}/preview"
PAGE_IMAGE_PATH = "/api/v1/kb/parse-jobs/{job_id}/pages/{page_no}"
RETRY_PATH = "/api/v1/kb/parse-jobs/retry/{job_id}"
DETAIL_PATH = "/api/v1/kb/parse-jobs/detail/{job_id}"
LIST_PATH = "/api/v1/kb/parse-jobs/list"


async def _prepare_tables() -> None:
    """补齐 kb 域表（与契约链路共用同一批表）。"""
    await ensure_pgvector_extension()
    await ensure_tables()


async def _upload(*, file_name: str, content: bytes, **form: str):
    """multipart 调用：ASGITransport 不走网络，后台任务在响应后由同一事件循环执行完。"""
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
        return await client.post(UPLOAD_PATH, files={"file": (file_name, content)}, data=form)


async def _cleanup(job_id: str) -> None:
    """清掉任务行、产物与步骤台账（管理端没有删除入口，只能按 job_id 直删）。"""
    async with async_session_factory() as session, session.begin():
        await session.execute(delete(KbParseResultModel).where(KbParseResultModel.job_id == job_id))
        await session.execute(delete(KbParseStepModel).where(KbParseStepModel.job_id == job_id))
        await session.execute(delete(KbParseJobModel).where(KbParseJobModel.uuid == job_id))


async def _count_jobs() -> int:
    """当前任务行总数：用来断言被拒的提交没有留下半成品。"""
    async with async_session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(KbParseJobModel))).scalar() or 0)


@requires_db
async def test_admin_upload_reaches_succeeded() -> None:
    """上传 md → 回执 → 后台解析完成：详情能读到解析产物与提交快照。"""
    await _prepare_tables()
    response = await _upload(
        file_name="vpn-guide.md",
        content="# VPN 申请\n\n在服务台提交申请，负责人审核后开通。\n\n## 排障\n\n先检查客户端版本。".encode(),
        resource_type="document",
        chunk="true",
        language="zh-CN",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    created: dict[str, Any] = body["data"]
    job_id = created["uuid"]
    try:
        assert created["resource_type"] == "document"
        assert created["status"] in {"queued", "running", "succeeded"}

        detail = await call("GET", f"/api/v1/kb/parse-jobs/detail/{job_id}")
        assert detail.status_code == 200
        payload = detail.json()["data"]
        assert payload["status"] == "succeeded"
        assert payload["progress"] == 100
        # 管理端提交与契约 #01 用同一套 file_meta 口径，靠 submitted_by 区分来源
        assert payload["file_meta"]["submitted_by"] == "admin"
        assert payload["file_meta"]["file_name"] == "vpn-guide.md"
        assert payload["file_meta"]["file_size"] == len(
            "# VPN 申请\n\n在服务台提交申请，负责人审核后开通。\n\n## 排障\n\n先检查客户端版本。".encode()
        )
        assert payload["file_meta"]["options"] == {"chunk": True, "language": "zh-CN"}
        assert payload["result"]["chunks"]
    finally:
        await _cleanup(job_id)


@requires_db
async def test_admin_upload_rejects_before_creating_job() -> None:
    """空文件与不支持的后缀都在建任务之前拒绝，列表里不留半成品任务行。"""
    await _prepare_tables()
    before = await _count_jobs()

    empty = await _upload(file_name="empty.md", content=b"")
    assert empty.status_code == 400
    assert "为空" in empty.json()["msg"]

    suffix = await _upload(file_name="setup.exe", content=b"MZ")
    assert suffix.status_code == 400
    assert ".exe" in suffix.json()["msg"]

    assert await _count_jobs() == before


@requires_db
async def test_admin_upload_rejects_oversized_file(monkeypatch) -> None:
    """超过 ``PARSE_MAX_FILE_BYTES`` 立刻 413（读的时候就中断，不是读完再判）。"""
    await _prepare_tables()
    monkeypatch.setattr(settings, "PARSE_MAX_FILE_BYTES", 16)
    response = await _upload(file_name="big.md", content=b"# title\n\n" + b"x" * 64)
    assert response.status_code == 413
    assert "上限" in response.json()["msg"]


@requires_db
async def test_admin_upload_generates_unique_job_ids() -> None:
    """同文件重复上传是两个任务：管理端没有契约侧的 job_id 幂等键。"""
    await _prepare_tables()
    content = "# 同一份文件\n\n内容一致，但每次提交都应产生新任务。".encode()
    first = await _upload(file_name="same.md", content=content)
    second = await _upload(file_name="same.md", content=content)
    assert first.status_code == 200
    assert second.status_code == 200
    first_id = first.json()["data"]["uuid"]
    second_id = second.json()["data"]["uuid"]
    try:
        assert first_id != second_id
        assert uuid.UUID(first_id).version == 4
    finally:
        await _cleanup(first_id)
        await _cleanup(second_id)


@requires_db
async def test_parse_job_list_projects_metadata_and_filters() -> None:
    """列表投影 file_meta 关键字段，并按文件名 / 契约标识 / 业务元数据键值下推过滤。"""
    await _prepare_tables()
    tag = uuid.uuid4().hex[:8]
    contract_id, upload_id = f"contract-{tag}", f"upload-{tag}"
    doc_id, tenant_id = f"doc-{tag}", f"tenant-{tag}"
    await PARSE_JOB_SERVICE.create_job(
        job_id=contract_id,
        resource_type="document",
        file_meta={
            "file_name": f"采购合同_{tag}.pdf",
            "doc_id": doc_id,
            "version_id": "v-2",
            "tenant_id": tenant_id,
            "file_id": f"file-{tag}",
            "file_size": 2048,
            "metadata": {"doc_type": "合同", "owner": "采购部"},
        },
    )
    await PARSE_JOB_SERVICE.create_job(
        job_id=upload_id,
        resource_type="document",
        file_meta={"file_name": f"上传手册_{tag}.md", "file_size": 12, "submitted_by": "admin"},
    )
    try:
        listed = await call("GET", f"{LIST_PATH}?doc_id={doc_id}")
        assert listed.status_code == 200
        items = listed.json()["data"]["items"]
        assert [item["uuid"] for item in items] == [contract_id]
        item = items[0]
        assert item["file_name"] == f"采购合同_{tag}.pdf"
        assert item["doc_id"] == doc_id
        assert item["version_id"] == "v-2"
        assert item["tenant_id"] == tenant_id
        assert item["file_size"] == 2048
        assert "file_meta" not in item

        # 管理端上传任务缺契约标识：投影为 null，不因缺键报错
        uploaded = (await call("GET", f"{LIST_PATH}?file_name=手册_{tag}")).json()["data"]["items"]
        assert [row["uuid"] for row in uploaded] == [upload_id]
        assert uploaded[0]["doc_id"] is None and uploaded[0]["version_id"] is None
        assert uploaded[0]["file_size"] == 12

        by_file_id = (await call("GET", f"{LIST_PATH}?file_id=file-{tag}")).json()["data"]["items"]
        assert [row["uuid"] for row in by_file_id] == [contract_id]

        # 元数据键精确 + 值模糊，只在本任务租户内验证，避免同库其它行干扰
        hit = (await call("GET", f"{LIST_PATH}?tenant_id={tenant_id}&metadata_key=owner&metadata_value=采购"))
        assert [row["uuid"] for row in hit.json()["data"]["items"]] == [contract_id]
        miss = (await call("GET", f"{LIST_PATH}?tenant_id={tenant_id}&metadata_key=owner&metadata_value=财务"))
        assert miss.json()["data"]["total"] == 0

        # 只填键 = 查「含该键的任务」（配合 tenant_id 收窄到本用例数据）
        keyed = (await call("GET", f"{LIST_PATH}?tenant_id={tenant_id}&metadata_key=doc_type"))
        assert [row["uuid"] for row in keyed.json()["data"]["items"]] == [contract_id]

        # 只填值不填键：忽略该条件，不退化成全表 JSON 扫描
        ignored = (await call("GET", f"{LIST_PATH}?tenant_id={tenant_id}&metadata_value=不存在的值"))
        assert [row["uuid"] for row in ignored.json()["data"]["items"]] == [contract_id]

        # 多条件 AND
        both = await call("GET", f"{LIST_PATH}?doc_id={doc_id}&file_name=上传手册")
        assert both.json()["data"]["total"] == 0
    finally:
        await _cleanup(contract_id)
        await _cleanup(upload_id)


async def _put_chunk(job_id: str, payload: dict[str, Any]):
    """``call`` 只收原始字节，这里统一序列化（与线上发出的字节口径一致）。"""
    return await call("PUT", UPDATE_CHUNK_PATH.format(job_id=job_id), body=json.dumps(payload).encode())


@requires_db
async def test_admin_update_chunk_marks_only_target() -> None:
    """编辑一条切片：只该条变化并打 ``edited``，其余切片不动、产物哈希保持原值。"""
    await _prepare_tables()
    # 每段都要超过 PARSE_CHUNK_SIZE（800 字符）：短段会被合成一个切片，验不出「只动一条」
    paragraph = "本段用于验证切片编辑只影响目标切片，其余切片保持原样。" * 30
    response = await _upload(
        file_name="edit-me.md",
        content=f"# 标题\n\n{paragraph}\n\n## 小节\n\n{paragraph}\n".encode(),
    )
    job_id = response.json()["data"]["uuid"]
    try:
        detail = (await call("GET", f"/api/v1/kb/parse-jobs/detail/{job_id}")).json()["data"]
        chunks = detail["result"]["chunks"]
        assert len(chunks) >= 2, "用例依赖多切片产物，才能验证「只动一条」"
        target = chunks[0]
        original_hash = detail["result"]["content_hash"]

        edited = await _put_chunk(job_id, {"seq": target["seq"], "content": "## 人工修正\n\n这段正文被运维改过。"})
        assert edited.status_code == 200
        out = edited.json()["data"]
        assert out["seq"] == target["seq"]
        assert out["edited"] is True
        assert out["content"] == "## 人工修正\n\n这段正文被运维改过。"
        assert out["edited_time"]

        after = (await call("GET", f"/api/v1/kb/parse-jobs/detail/{job_id}")).json()["data"]
        # 哈希代表整篇解析文本：切片改过也不重算，避免出现「哈希与内容都变了却无从追溯」
        assert after["result"]["content_hash"] == original_hash
        hit = next(item for item in after["result"]["chunks"] if item["seq"] == target["seq"])
        assert hit["content"] == "## 人工修正\n\n这段正文被运维改过。"
        assert hit["edited"] is True
        others = [item for item in after["result"]["chunks"] if item["seq"] != target["seq"]]
        assert all("edited" not in item for item in others)
    finally:
        await _cleanup(job_id)


@requires_db
async def test_admin_update_chunk_rejects_unknown_target() -> None:
    """seq 不存在与任务不存在都回 404：不把「改错了对象」当成静默成功。"""
    await _prepare_tables()
    response = await _upload(file_name="missing-seq.md", content="# 标题\n\n只有一段正文。".encode())
    job_id = response.json()["data"]["uuid"]
    try:
        bad_seq = await _put_chunk(job_id, {"seq": 999, "content": "无处可去的正文"})
        assert bad_seq.status_code == 404
        assert "999" in bad_seq.json()["msg"]

        ghost = await _put_chunk("not-exists-job", {"seq": 1, "content": "任务不存在"})
        assert ghost.status_code == 404
    finally:
        await _cleanup(job_id)


async def _publish(job_id: str, payload: dict[str, Any]):
    """发布请求体很小，同样统一序列化后发原始字节。"""
    return await call("POST", PUBLISH_PATH.format(job_id=job_id), body=json.dumps(payload).encode())


async def _drop_publication(publication_id: str) -> None:
    """连发布单元带快照/切片一起物理删（测试只关心本次写入的结果）。"""
    async with async_session_factory() as session, session.begin():
        await KbPublicationCRUD(session).delete_cascade(publication_id=publication_id)


@requires_db
async def test_admin_publish_writes_approved_chunks_verbatim() -> None:
    """产物写入知识平台：切片原样入库、回执回填产物行，二次提交 409。"""
    await _prepare_tables()
    # 每段超过 PARSE_CHUNK_SIZE：否则产物只有一条切片，验不出「不被重新切分/合并」
    paragraph = "本段用于验证发布链路按产物切片原样入库，不做二次切分。" * 30
    response = await _upload(
        file_name="publish-me.md",
        content=f"# 标题\n\n{paragraph}\n\n## 小节\n\n{paragraph}\n".encode(),
    )
    job_id = response.json()["data"]["uuid"]
    publication_id: str | None = None
    try:
        detail = (await call("GET", f"/api/v1/kb/parse-jobs/detail/{job_id}")).json()["data"]
        chunks = detail["result"]["chunks"]
        assert len(chunks) >= 2, "用例依赖多切片产物，才能验证切片边界没被重切修正"
        target = chunks[0]
        edited_text = "## 人工修正\n\n这段正文在写入前被运维改过。"
        assert (await _put_chunk(job_id, {"seq": target["seq"], "content": edited_text})).status_code == 200

        published = await _publish(job_id, {"title": "发布链路用例文档", "category": "运维"})
        assert published.status_code == 200
        receipt = published.json()["data"]
        publication_id = receipt["publication_id"]
        assert receipt["job_id"] == job_id
        assert receipt["revision"] == 1
        assert receipt["chunk_count"] == len(chunks)
        assert receipt["content_hash"].startswith("sha256:")
        assert receipt["searchable"] is True
        assert receipt["published_time"]

        # 入库切片与产物逐条对应：条数、顺序、人工修订都要一致（重切分会合并短段）
        expected = [edited_text if item["seq"] == target["seq"] else item["content"] for item in chunks]
        async with async_session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(KbChunkModel)
                        .where(KbChunkModel.publication_id == publication_id)
                        .order_by(KbChunkModel.seq)
                    )
                )
                .scalars()
                .all()
            )
        assert [row.seq for row in rows] == list(range(1, len(expected) + 1))
        assert [row.content for row in rows] == [text.strip() for text in expected]

        # 回执回填产物行：既是页面上的「已写入」，也是重复写入的唯一拦截依据
        after = (await call("GET", f"/api/v1/kb/parse-jobs/detail/{job_id}")).json()["data"]["result"]
        assert after["publication_id"] == publication_id
        assert after["published_time"]

        again = await _publish(job_id, {"title": "重复提交不应再生成一个发布单元"})
        assert again.status_code == 409
        assert publication_id in again.json()["msg"]

        ghost = await _publish("not-exists-job", {})
        assert ghost.status_code == 404
    finally:
        if publication_id:
            await _drop_publication(publication_id)
        await _cleanup(job_id)


async def _mark_failed(job_id: str, *, step: str) -> None:
    """手工把任务与某一步改判失败：模拟「跑过但没成功」，用于验证断点续跑。"""
    async with async_session_factory() as session, session.begin():
        await session.execute(
            update(KbParseJobModel)
            .where(KbParseJobModel.uuid == job_id)
            .values(status="failed", progress=95, error_code="PARSE_FAILED", error_message="用例构造的失败")
        )
        await session.execute(
            update(KbParseStepModel)
            .where(KbParseStepModel.job_id == job_id, KbParseStepModel.step == step)
            .values(status="failed", error_code="CASE_FAILED", error_message="用例构造的失败")
        )


@requires_db
async def test_admin_detail_exposes_step_timeline(monkeypatch) -> None:
    """详情与步骤接口都能看到每步状态：对象存储未启用时归档/页图记 skipped 而不是 failed。"""
    await _prepare_tables()
    monkeypatch.setattr(settings, "S3_ENABLE", False)
    response = await _upload(
        file_name="steps.md",
        content="# 步骤\n\n这段正文用来生成至少一个切片，验证步骤台账每行都有状态与耗时。".encode(),
    )
    job_id = response.json()["data"]["uuid"]
    try:
        detail = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        assert detail["status"] == "succeeded"
        assert detail["attempt"] == 1
        steps = {item["step"]: item for item in detail["steps"]}
        assert steps["preprocess"]["status"] == "succeeded"
        assert steps["preprocess"]["detail"]["kind"] == "markdown"
        assert steps["extract"]["status"] == "succeeded"
        assert steps["chunk"]["status"] == "succeeded"
        assert steps["persist"]["status"] == "succeeded"
        assert steps["artifacts"]["status"] == "skipped"
        assert "对象存储未启用" in steps["artifacts"]["error_message"]
        assert steps["extract"]["duration_ms"] is not None
        assert steps["extract"]["detail"]["chars"] > 0
        # 产物归档不可用时不给假地址，也不影响任务成功
        assert detail["artifact_urls"] is None
        # 对象存储关闭时预处理 PDF 没有归档也没有预览地址（前端据此隐藏预览入口）
        assert steps["preprocess"]["preview_url"] is None

        listed = (await call("GET", STEPS_PATH.format(job_id=job_id))).json()["data"]
        assert [item["step"] for item in listed] == [
            "preprocess",
            "extract",
            "artifacts",
            "chunk",
            "pages",
            "suggest",
            "persist",
        ]
        assert all(item["attempt"] == 1 for item in listed)
        assert all(item["preview_url"] is None for item in listed)
    finally:
        await _cleanup(job_id)


@requires_db
async def test_preprocess_preview_streams_archived_pdf(monkeypatch) -> None:
    """预览由本服务代理读取：同源返回 application/pdf，pdf.js 不再直连对象存储。"""
    await _prepare_tables()
    response = await _upload(
        file_name="preview.md",
        content="# 预览\n\n这段正文用于生成步骤台账，预览接口只关心 preprocess 行的对象键。".encode(),
    )
    job_id = response.json()["data"]["uuid"]
    try:
        async with async_session_factory() as session, session.begin():
            await session.execute(
                update(KbParseStepModel)
                .where(KbParseStepModel.job_id == job_id, KbParseStepModel.step == "preprocess")
                .values(output={"object_key": f"parse-normalized/{job_id}/1/normalized.pdf"})
            )
        monkeypatch.setattr(admin_service_module, "artifacts_available", lambda: True)
        monkeypatch.setattr(admin_service_module, "load_normalized", lambda key: b"%PDF-1.4 preview")

        preview = await call("GET", PREVIEW_PATH.format(job_id=job_id))
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "application/pdf"
        assert preview.headers["content-disposition"].startswith("inline")
        assert preview.content == b"%PDF-1.4 preview"

        partial = await call(
            "GET", PREVIEW_PATH.format(job_id=job_id), headers={"Range": "bytes=0-3"}
        )
        assert partial.status_code == 206
        assert partial.content == b"%PDF"
        assert partial.headers["content-range"] == "bytes 0-3/16"

        listed = (await call("GET", STEPS_PATH.format(job_id=job_id))).json()["data"]
        preprocess = next(item for item in listed if item["step"] == "preprocess")
        assert preprocess["preview_url"] == f"/kb/parse-jobs/preprocess/{job_id}/preview?attempt=1"
    finally:
        await _cleanup(job_id)


@requires_db
async def test_preprocess_preview_missing_job_returns_404() -> None:
    response = await call("GET", PREVIEW_PATH.format(job_id=f"missing-{uuid.uuid4().hex}"))
    assert response.status_code == 404


@requires_db
async def test_admin_retry_resumes_from_failed_step(monkeypatch) -> None:
    """重跑从失败那一步继续：前一阶段的切片快照直接复用，产物不变、历史台账不覆盖。"""
    await _prepare_tables()
    monkeypatch.setattr(settings, "S3_ENABLE", False)
    response = await _upload(
        file_name="retry-me.md",
        content="# 续跑\n\n这段正文用于验证从失败步骤重跑不会重新解析，而是复用上一轮的切片快照。".encode(),
    )
    job_id = response.json()["data"]["uuid"]
    try:
        before = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        await _mark_failed(job_id, step="persist")

        retried = await call("POST", RETRY_PATH.format(job_id=job_id), body=b"{}")
        assert retried.status_code == 200
        receipt = retried.json()["data"]
        assert receipt["attempt"] == 2
        assert receipt["status"] in {"queued", "running", "succeeded"}

        after = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        assert after["status"] == "succeeded"
        assert after["attempt"] == 2
        assert after["result"]["chunks"] == before["result"]["chunks"]
        # 两轮都在台账里：历史不能被新执行覆盖
        assert {item["attempt"] for item in after["steps"]} == {1, 2}
        # 只重跑 persist：extract/chunk 走的是上一轮的快照，没有重新解析
        assert [item["step"] for item in after["steps"] if item["attempt"] == 2] == ["persist"]
    finally:
        await _cleanup(job_id)


@requires_db
async def test_admin_retry_rejects_succeeded_job() -> None:
    """已成功的任务不允许重跑（除仅重切片外）：切片可能已人工修订并写入知识平台。"""
    await _prepare_tables()
    response = await _upload(file_name="done.md", content="# 已完成\n\n这段正文用于验证成功任务不允许重跑。".encode())
    job_id = response.json()["data"]["uuid"]
    try:
        retried = await call("POST", RETRY_PATH.format(job_id=job_id), body=b"{}")
        assert retried.status_code == 409
        assert "已成功" in retried.json()["msg"]

        # 换起点也不行：除 chunk 之外，成功任务一律不能重跑
        from_suggest = await call(
            "POST", RETRY_PATH.format(job_id=job_id), body=json.dumps({"from_step": "suggest"}).encode()
        )
        assert from_suggest.status_code == 409

        ghost = await call("POST", RETRY_PATH.format(job_id="not-exists-job"), body=b"{}")
        assert ghost.status_code == 404
    finally:
        await _cleanup(job_id)


@requires_db
async def test_admin_retry_chunk_reslices_succeeded_job(monkeypatch) -> None:
    """已成功的任务只重切片：起点停在 chunk，不出新的 extract/artifacts 步骤。

    换切块口径是切片的常态需求，而重新解析一次是分钟级成本：chunk 步只吃 extract
    快照里的正文与页码，所以续跑不能被回退到 extract。
    """
    await _prepare_tables()
    monkeypatch.setattr(settings, "S3_ENABLE", False)
    section = "这一节讲办理环节的注意事项与常见退回原因。" * 12
    content = "\n\n".join(f"## 第{index}节\n\n{section}" for index in range(1, 4)).encode()
    response = await _upload(file_name="reslice.md", content=content)
    job_id = response.json()["data"]["uuid"]
    try:
        before = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        # 调小分片尺寸即换了一套切块口径；重叠同步调小，否则不满足"重叠 < 分片长度"
        monkeypatch.setattr(settings, "PARSE_CHUNK_SIZE", 120)
        monkeypatch.setattr(settings, "PARSE_CHUNK_OVERLAP", 20)

        retried = await call(
            "POST", RETRY_PATH.format(job_id=job_id), body=json.dumps({"from_step": "chunk"}).encode()
        )
        assert retried.status_code == 200
        assert retried.json()["data"]["attempt"] == 2

        after = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        assert after["status"] == "succeeded"
        assert after["attempt"] == 2
        # 切片按新口径重算：条数与旧口径不同；seq 仍然连续
        chunks = after["result"]["chunks"]
        assert len(chunks) > len(before["result"]["chunks"])
        assert [item["seq"] for item in chunks] == list(range(1, len(chunks) + 1))
        # 台账只看得到 chunk 之后的步骤：解析与产物归档都没有重跑
        assert [item["step"] for item in after["steps"] if item["attempt"] == 2] == [
            "chunk",
            "pages",
            "suggest",
            "persist",
        ]
    finally:
        await _cleanup(job_id)


@requires_db
async def test_admin_retry_chunk_rejects_edited_chunks() -> None:
    """产物里有人工修订过的切片时拒绝重切片：不能让新口径把审核过的正文冲掉。"""
    await _prepare_tables()
    response = await _upload(file_name="edited.md", content="# 标题\n\n这段正文会被人工改写。".encode())
    job_id = response.json()["data"]["uuid"]
    try:
        edited = await _put_chunk(job_id, {"seq": 1, "content": "人工修订后的正文。"})
        assert edited.status_code == 200

        retried = await call(
            "POST", RETRY_PATH.format(job_id=job_id), body=json.dumps({"from_step": "chunk"}).encode()
        )
        assert retried.status_code == 409
        assert "人工编辑" in retried.json()["msg"]

        # 拒绝后任务状态与产物都不应被动过
        after = (await call("GET", DETAIL_PATH.format(job_id=job_id))).json()["data"]
        assert after["status"] == "succeeded" and after["attempt"] == 1
        assert after["result"]["chunks"][0]["content"] == "人工修订后的正文。"
    finally:
        await _cleanup(job_id)


@requires_db
async def test_stale_attempt_write_is_dropped() -> None:
    """重跑后旧 attempt 的写库必须被丢弃：否则卡死的旧执行会覆盖新一轮的状态。"""
    job_id = f"retry-{uuid.uuid4().hex[:12]}"
    snapshot, created = await PARSE_JOB_SERVICE.create_job(
        job_id=job_id, resource_type="document", file_meta={"file_name": "a.md"}
    )
    assert created and snapshot.attempt == 1
    try:
        assert await PARSE_JOB_SERVICE.fail(job_id, error_code="PARSE_FAILED", error_message="首次失败", attempt=1)
        requeued, reason = await PARSE_JOB_SERVICE.requeue(job_id)
        assert reason is None and requeued is not None and requeued.attempt == 2

        # 旧执行迟到的结果：attempt 已过期，写入被丢弃
        assert not await PARSE_JOB_SERVICE.fail(job_id, error_code="PARSE_FAILED", error_message="迟到", attempt=1)
        current = await PARSE_JOB_SERVICE.get_snapshot(job_id)
        assert current is not None
        assert current.status == "queued"
        assert current.error_message is None
    finally:
        await _cleanup(job_id)


# ---------- 按需单页页图（服务层，不连库/对象存储）----------


def _wire_pdf_source(monkeypatch: pytest.MonkeyPatch, job_id: str, *, data: bytes | None = b"%PDF-1.4 fake") -> list[str]:
    """把「取归一化 PDF」整条链换成假实现，返回被下载过的对象键。

    ``data=None`` 模拟对象已被清理（读取抛错），其余情况直接回固定字节。
    """
    fetched: list[str] = []

    class _Steps:
        async def list_steps(self, _job_id: str) -> list[Any]:
            return [
                SimpleNamespace(
                    step="preprocess",
                    attempt=1,
                    output={"object_key": f"parse-normalized/{job_id}/1/normalized.pdf"},
                )
            ]

    def _load(key: str) -> bytes:
        fetched.append(key)
        if data is None:
            raise RuntimeError("对象已被生命周期规则清理")
        return data

    monkeypatch.setattr(admin_service_module, "STEP_SERVICE", _Steps())
    monkeypatch.setattr(admin_service_module, "artifacts_available", lambda: True)
    monkeypatch.setattr(admin_service_module, "load_normalized", _load)
    monkeypatch.setattr(admin_service_module, "preview_available", lambda: True)
    return fetched


async def test_lazy_page_reuses_existing_object_without_rendering(monkeypatch: pytest.MonkeyPatch) -> None:
    """对象已存在：不下载 PDF、不渲染、不重复上传，只回报带新签名的四个字段。"""
    fetched = _wire_pdf_source(monkeypatch, "job-lazy")
    monkeypatch.setattr(
        admin_service_module,
        "page_image_row",
        lambda job_id, page_no, **_: {
            "page_no": page_no,
            "width": 120,
            "height": 200,
            "image_url": f"https://obs.example.com/{job_id}/page-{page_no}.png",
        },
    )
    monkeypatch.setattr(admin_service_module, "render_pdf_page", lambda *_a, **_k: pytest.fail("对象已存在时不该再渲染"))

    row = await KbParseJobAdminService(None).load_page_image("job-lazy", 5)

    assert row.model_dump() == {
        "page_no": 5,
        "width": 120,
        "height": 200,
        "image_url": "https://obs.example.com/job-lazy/page-5.png",
    }
    assert fetched == [], "快路径不该把整份归一化 PDF 拉一遍"


async def test_lazy_page_renders_and_stores_the_requested_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有页图时：读归档 PDF → 只渲染那一页 → 写共享对象键 → 回四字段。"""
    fetched = _wire_pdf_source(monkeypatch, "job-lazy")
    monkeypatch.setattr(admin_service_module, "page_image_row", lambda *_a, **_k: None)
    monkeypatch.setattr(settings, "PARSE_PREVIEW_SCALE", 2.0)

    rendered: list[tuple[int, float]] = []
    stored: list[RenderedPage] = []

    def _render(data: bytes, page_no: int, *, scale: float) -> RenderedPage:
        assert data == b"%PDF-1.4 fake"
        rendered.append((page_no, scale))
        return RenderedPage(page_no=page_no, width=120, height=200, data=b"png")

    def _store(job_id: str, page: RenderedPage, **_: Any) -> dict[str, Any]:
        stored.append(page)
        return {
            "page_no": page.page_no,
            "width": page.width,
            "height": page.height,
            "image_url": f"https://obs.example.com/{job_id}/lazy.png",
        }

    monkeypatch.setattr(admin_service_module, "render_pdf_page", _render)
    monkeypatch.setattr(admin_service_module, "store_page_image", _store)

    row = await KbParseJobAdminService(None).load_page_image("job-lazy", 51)

    assert fetched == ["parse-normalized/job-lazy/1/normalized.pdf"]
    assert rendered == [(51, 2.0)]
    assert [page.page_no for page in stored] == [51]
    assert set(row.model_dump()) == {"page_no", "width", "height", "image_url"}
    assert row.image_url == "https://obs.example.com/job-lazy/lazy.png"


async def test_lazy_page_out_of_range_is_readable_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """页码越过文档末尾：404 说清共几页，而不是抛未捕获的 500。"""
    _wire_pdf_source(monkeypatch, "job-lazy")
    monkeypatch.setattr(admin_service_module, "page_image_row", lambda *_a, **_k: None)

    def _boom(*_a: Any, **_k: Any) -> RenderedPage:
        raise PdfPageOutOfRangeError(99, 13)

    monkeypatch.setattr(admin_service_module, "render_pdf_page", _boom)

    with pytest.raises(CustomException) as exc:
        await KbParseJobAdminService(None).load_page_image("job-lazy", 99)

    assert exc.value.status_code == 404
    assert "第 99 页不存在" in str(exc.value) and "共 13 页" in str(exc.value)


async def test_lazy_page_without_preview_capability(monkeypatch: pytest.MonkeyPatch) -> None:
    """预览能力关闭：立刻给可读错误，不先去下载 PDF（避免一个没意义的 500）。"""
    fetched = _wire_pdf_source(monkeypatch, "job-lazy")
    monkeypatch.setattr(admin_service_module, "preview_available", lambda: False)

    with pytest.raises(CustomException) as exc:
        await KbParseJobAdminService(None).load_page_image("job-lazy", 5)

    assert exc.value.status_code == 409
    assert "未开启" in str(exc.value)
    assert fetched == []


async def test_lazy_page_when_pdf_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """归一化 PDF 读不到（对象被清理）：沿用预览链路的 404 话术，不把底层异常上抛成 500。"""
    _wire_pdf_source(monkeypatch, "job-lazy", data=None)
    monkeypatch.setattr(admin_service_module, "page_image_row", lambda *_a, **_k: None)

    with pytest.raises(CustomException) as exc:
        await KbParseJobAdminService(None).load_page_image("job-lazy", 5)

    assert exc.value.status_code == 404
    assert "预处理 PDF" in str(exc.value)


@requires_db
async def test_page_image_endpoint_returns_four_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """路由层只钉两件事：响应是「信封 + 四字段」，页码从 1 起在入口就拦住。"""
    await _prepare_tables()
    job_id = f"page-{uuid.uuid4().hex[:12]}"
    await PARSE_JOB_SERVICE.create_job(job_id=job_id, resource_type="document", file_meta={"file_name": "a.pdf"})
    try:
        monkeypatch.setattr(admin_service_module, "preview_available", lambda: True)
        monkeypatch.setattr(
            admin_service_module,
            "page_image_row",
            lambda _job, page_no, **_: {
                "page_no": page_no,
                "width": 120,
                "height": 200,
                "image_url": "https://obs.example.com/page-51.png",
            },
        )

        ok = await call("GET", PAGE_IMAGE_PATH.format(job_id=job_id, page_no=51))
        assert ok.status_code == 200
        assert ok.json()["data"] == {
            "page_no": 51,
            "width": 120,
            "height": 200,
            "image_url": "https://obs.example.com/page-51.png",
        }

        invalid = await call("GET", PAGE_IMAGE_PATH.format(job_id=job_id, page_no=0))
        assert invalid.status_code == 422
    finally:
        await _cleanup(job_id)
