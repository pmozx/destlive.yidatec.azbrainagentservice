"""复核申诉管理端接口（语音质检 → 复核与申诉的发起、查询与决定）。"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.response import ResponseSchema, SuccessResponse
from app.core.base_schema import PageResultSchema, PaginationQueryParam
from app.core.dependencies import db_getter
from app.core.query import PageRequest
from app.core.router_class import ApiLogRoute

from .schema import (
    VoiceReviewCreateSchema,
    VoiceReviewOutSchema,
    VoiceReviewQueryParam,
    VoiceReviewUpdateSchema,
)
from .service import VoiceReviewService

VoiceReviewRouter = APIRouter(route_class=ApiLogRoute, prefix="/reviews", tags=["语音质检复核申诉"])


@VoiceReviewRouter.get(
    "/list",
    summary="01-分页查询复核记录",
    response_model=ResponseSchema[PageResultSchema[VoiceReviewOutSchema]],
)
async def get_review_list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[VoiceReviewQueryParam, Query()],
) -> JSONResponse:
    """分页查询复核与申诉记录（按任务 / 结果 / 规则 / 发起人 / 状态筛选）。"""
    result_dict = await VoiceReviewService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询复核记录成功")


@VoiceReviewRouter.get(
    "/detail/{review_id}",
    summary="02-查询复核记录详情",
    response_model=ResponseSchema[VoiceReviewOutSchema],
)
async def get_review_detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        review_id: Annotated[str, Path(description="复核业务标识", min_length=1)],
) -> JSONResponse:
    """查询单条复核记录。"""
    result_dict = await VoiceReviewService(db).detail(review_id=review_id)
    return SuccessResponse(data=result_dict, msg="获取复核记录详情成功")


@VoiceReviewRouter.post(
    "/create",
    summary="03-发起申诉 / 修正（服务端快照原值）",
    response_model=ResponseSchema[VoiceReviewOutSchema],
)
async def create_review_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        data: Annotated[VoiceReviewCreateSchema, Body(description="复核记录")],
) -> JSONResponse:
    """发起申诉或修正；original_value 由服务端从 qc_result 快照，不覆盖原始判定。"""
    result_dict = await VoiceReviewService(db).create(data=data)
    return SuccessResponse(data=result_dict, msg="发起复核成功")


@VoiceReviewRouter.put(
    "/update/{review_id}",
    summary="04-复核决定（决定人须与发起人不同）",
    response_model=ResponseSchema[VoiceReviewOutSchema],
)
async def update_review_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        review_id: Annotated[str, Path(description="复核业务标识", min_length=1)],
        data: Annotated[VoiceReviewUpdateSchema, Body(description="复核决定（只传要改的字段）")],
) -> JSONResponse:
    """更新复核记录；仅 pending 可改，终态后不可再改，决定人不能与发起人相同。"""
    result_dict = await VoiceReviewService(db).update(review_id=review_id, data=data)
    return SuccessResponse(data=result_dict, msg="更新复核记录成功")
