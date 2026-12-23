"""发布态原文预览 Controller：按发布单元取 PDF / 原件，支持 Range。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import db_getter
from app.utils.http_range import build_file_response

from .service import KbDocumentPreviewService

KbDocumentRouter = APIRouter(prefix="/documents", tags=["203-知识文档"])


@KbDocumentRouter.get(
    "/{publication_id}/preview",
    summary="03-预览发布单元原文",
    response_class=Response,
    responses={200: {"description": "PDF / 原件字节流或原件地址重定向"}},
)
async def preview_document_controller(
    request: Request,
    db: Annotated[AsyncSession, Depends(db_getter)],
    publication_id: Annotated[str, Path(description="发布单元 ID", min_length=1, max_length=64)],
    user_id: Annotated[str, Query(min_length=1, max_length=64, description="用户主键（数字字符串），决定授权范围")],
    page: Annotated[int, Query(ge=1, description="期望页码；仅作为前端阅读器定位提示")] = 1,
    revision: Annotated[int | None, Query(ge=1, description="历史版本号；传入后固定预览该版本，省略为当前生效版本")] = None,
) -> Response:
    """返回归一化 PDF 或原件；支持 ``Range`` 供 pdf.js 按块加载。"""
    payload = await KbDocumentPreviewService(db).load(
        publication_id=publication_id,
        user_id=user_id,
        page=page,
        revision=revision,
    )
    if payload.redirect_url:
        return RedirectResponse(payload.redirect_url, status_code=307)
    return build_file_response(
        request,
        payload.data,
        media_type=payload.media_type,
        filename=payload.filename,
        inline=payload.inline,
    )
