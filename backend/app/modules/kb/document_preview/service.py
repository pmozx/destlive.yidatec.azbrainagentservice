"""发布态原文预览服务：授权 → 归档 PDF → 解析产物 → 原件，逐级回退。

发布单元与解析任务之间没有库级强关联，所以回退链本身就是「尽力而为」：
1. 发布时归档的归一化 PDF（``kb-documents/<publication>/<revision>/normalized.pdf``）；
2. 解析产物回执里的 ``publication_id`` 反查任务；
3. 版本行 ``metadata.parse_job_id``（管理端写入时落下的强指针）；
4. ``file_meta.doc_id == publication.resource_id`` 的启发式反查；
5. 任务原件对象（管理台上传）或原件地址（契约写入，回 307 由浏览器直达）。

任何一级缺失都不算错误，只有全部落空才 404；未授权与不存在同一个出口，不泄漏存在性。
"""

import asyncio
import mimetypes
from dataclasses import dataclass
from pathlib import PurePosixPath

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import CustomException
from app.core.logger import logger

from ..parse_job.admin_service import KbParseJobAdminService
from ..parse_job.crud import KbParseJobCRUD, ensure_parse_job_schema
from ..parse_job.model import KbParseJobModel
from ..parse_result.crud import KbParseResultCRUD
from ..publication.crud import KbPublicationCRUD
from ..publication.model import KbPublicationModel
from ..retrieval.service import KbRetrievalService, RetrievalAuthorizationUnavailable
from ..revision.crud import KbRevisionCRUD
from .artifacts import (
    load_publication_pdf,
    load_source_object,
    publication_archive_available,
    publication_pdf_exists,
    source_object_exists,
)
from .paths import publication_pdf_key

_PREVIEW_UNAVAILABLE = "该文档暂无可预览的原文。"


@dataclass(frozen=True)
class PreviewPayload:
    """预览结果：内存字节或外部地址（两者互斥）。"""

    data: bytes = b""
    media_type: str = "application/pdf"
    filename: str = "preview.pdf"
    inline: bool = True
    redirect_url: str | None = None


class KbDocumentPreviewService:
    """按发布单元读取预览内容（只读，不写任何状态）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def load(
        self, *, publication_id: str, user_id: str, page: int = 1, revision: int | None = None
    ) -> PreviewPayload:
        """取该发布单元的预览内容；未授权与不存在都按 404。

        传入 ``revision`` 时固定预览该历史版本（归档 PDF 与来源指针都按该版本解析），
        不传则预览当前生效版本。

        Args:
            publication_id: 发布单元 ID。
            user_id: 稳定数字主键的字符串形式，决定授权范围。
            page: 期望页码；只做入参校验，PDF 由前端阅读器定位。
            revision: 历史版本号；为空表示当前生效版本。
        """
        del page  # 页码交给 pdf.js；服务端只回整份 PDF
        publication = await KbPublicationCRUD(self.db).get(publication_id=publication_id)
        if publication is None or publication.status == "deleted":
            raise CustomException(msg="文档不存在或无权访问。", status_code=status.HTTP_404_NOT_FOUND)
        await self._ensure_visible(publication_id, user_id)

        target_revision = revision if revision is not None else publication.current_revision
        archived = await self._archived_pdf(publication, target_revision)
        if archived is not None:
            return PreviewPayload(data=archived, filename="normalized.pdf")

        job_id = await self._resolve_job_id(publication, target_revision)
        if job_id:
            normalized = await self._normalized_pdf(job_id)
            if normalized is not None:
                return PreviewPayload(data=normalized, filename="normalized.pdf")
            job = await KbParseJobCRUD(self.db).get(uuid=job_id)
            if job is not None:
                return await self._original_payload(job)
        raise CustomException(msg=_PREVIEW_UNAVAILABLE, status_code=status.HTTP_404_NOT_FOUND)

    async def _ensure_visible(self, publication_id: str, user_id: str) -> None:
        """授权失败与不存在同一口径：无权限不暴露文档是否存在。"""
        try:
            visible = await KbRetrievalService().authorize_publications(user_id, [publication_id])
        except RetrievalAuthorizationUnavailable as exc:
            raise CustomException(msg=str(exc), status_code=status.HTTP_503_SERVICE_UNAVAILABLE) from exc
        if publication_id not in visible:
            raise CustomException(msg="文档不存在或无权访问。", status_code=status.HTTP_404_NOT_FOUND)

    async def _archived_pdf(self, publication: KbPublicationModel, revision: int) -> bytes | None:
        """发布时归档的归一化 PDF；未开启对象存储或对象已被清理时返回 None。"""
        if not publication_archive_available():
            return None
        key = publication_pdf_key(publication.publication_id, revision)
        try:
            if not await asyncio.to_thread(publication_pdf_exists, key):
                return None
            return await asyncio.to_thread(load_publication_pdf, key)
        except Exception as exc:  # noqa: BLE001 存储故障按「这一级不可用」继续回退
            logger.warning("发布态预览 PDF 读取失败（publication={} key={}）：{}", publication.publication_id, key, exc)
            return None

    async def _resolve_job_id(self, publication: KbPublicationModel, revision: int) -> str | None:
        """按回执 → 版本来源指针 → doc_id 启发式的顺序找解析任务。"""
        if revision != publication.current_revision:
            # 历史版本只认该版本自己的来源指针，避免拿当前版本的原件冒充旧版
            old = await KbRevisionCRUD(self.db).get_by_revision(
                publication_id=publication.publication_id,
                revision=revision,
            )
            if old is None:
                return None
            job_id = str(old.source_job_id or "").strip()
            if not job_id:
                job_id = str((old.metadata_ or {}).get("parse_job_id") or "").strip()
            return job_id or None

        result = await KbParseResultCRUD(self.db).get_by_publication(publication.publication_id)
        if result is not None:
            return result.job_id

        revision_row = await KbRevisionCRUD(self.db).get_by_revision(
            publication_id=publication.publication_id,
            revision=revision,
        )
        if revision_row is not None:
            # 类型化指针是管理端新写入的权威值；老行 / 契约行只有 metadata 弱指针
            job_id = str(revision_row.source_job_id or "").strip()
            if not job_id:
                job_id = str((revision_row.metadata_ or {}).get("parse_job_id") or "").strip()
            if job_id:
                return job_id

        if not publication.resource_id:
            return None
        await ensure_parse_job_schema()
        row = await self.db.execute(
            select(KbParseJobModel.uuid)
            .where(KbParseJobModel.file_meta["doc_id"].astext == publication.resource_id)
            .order_by(KbParseJobModel.created_time.desc())
            .limit(1)
        )
        return row.scalar_one_or_none()

    async def _normalized_pdf(self, job_id: str) -> bytes | None:
        """解析任务归档的归一化 PDF；没有预处理产物时返回 None（继续走原件）。"""
        try:
            return await KbParseJobAdminService(self.db).load_preprocess_pdf(job_id)
        except CustomException:
            return None

    async def _original_payload(self, job: KbParseJobModel) -> PreviewPayload:
        """原件回退：管理台上传回字节（附件下载），契约写入回 307 直达原地址。"""
        meta = job.file_meta or {}
        object_key = str(meta.get("object_key") or "")
        if object_key and publication_archive_available():
            try:
                if await asyncio.to_thread(source_object_exists, object_key):
                    data = await asyncio.to_thread(load_source_object, object_key)
                    filename = str(meta.get("file_name") or PurePosixPath(object_key).name or "original")
                    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
                    return PreviewPayload(data=data, media_type=media_type, filename=filename, inline=False)
            except Exception as exc:  # noqa: BLE001 原件读取失败继续尝试地址回退
                logger.warning("预览原件读取失败（job={} key={}）：{}", job.uuid, object_key, exc)

        file_url = str(meta.get("file_url") or "").strip()
        if file_url:
            return PreviewPayload(redirect_url=file_url)
        raise CustomException(msg=_PREVIEW_UNAVAILABLE, status_code=status.HTTP_404_NOT_FOUND)
