"""管理发现管理端接口（语音质检 → 管理发现的增改查与处理状态跟踪）。"""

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
    VoiceFindingCreateSchema,
    VoiceFindingOutSchema,
    VoiceFindingQueryParam,
    VoiceFindingUpdateSchema,
)
from .service import VoiceFindingService

VoiceFindingRouter = APIRouter(route_class=ApiLogRoute, prefix="/findings", tags=["语音质检管理发现"])


@VoiceFindingRouter.get(
    "/list",
    summary="01-分页查询管理发现",
    response_model=ResponseSchema[PageResultSchema[VoiceFindingOutSchema]],
)
async def get_finding_list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[VoiceFindingQueryParam, Query()],
) -> JSONResponse:
    """分页查询跨通话管理发现（按范围 / 类型 / 严重度 / 状态筛选）。"""
    result_dict = await VoiceFindingService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询管理发现成功")


@VoiceFindingRouter.get(
    "/detail/{finding_id}",
    summary="02-查询管理发现详情",
    response_model=ResponseSchema[VoiceFindingOutSchema],
)
async def get_finding_detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        finding_id: Annotated[str, Path(description="管理发现业务标识", min_length=1)],
) -> JSONResponse:
    """查询单条管理发现。"""
    result_dict = await VoiceFindingService(db).detail(finding_id=finding_id)
    return SuccessResponse(data=result_dict, msg="获取管理发现详情成功")


@VoiceFindingRouter.post(
    "/create",
    summary="03-登记管理发现（证据引用回查报告 / 规则判定行）",
    response_model=ResponseSchema[VoiceFindingOutSchema],
)
async def create_finding_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        data: Annotated[VoiceFindingCreateSchema, Body(description="管理发现")],
) -> JSONResponse:
    """登记一条跨通话管理发现；证据引用必须回查得到对应报告 / 判定行。"""
    result_dict = await VoiceFindingService(db).create(data=data)
    return SuccessResponse(data=result_dict, msg="登记管理发现成功")


@VoiceFindingRouter.put(
    "/update/{finding_id}",
    summary="04-更新管理发现处理状态",
    response_model=ResponseSchema[VoiceFindingOutSchema],
)
async def update_finding_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        finding_id: Annotated[str, Path(description="管理发现业务标识", min_length=1)],
        data: Annotated[VoiceFindingUpdateSchema, Body(description="管理发现（只传要改的字段）")],
) -> JSONResponse:
    """更新管理发现与处理状态（完成后记录完成时间，重新打开清空）。"""
    result_dict = await VoiceFindingService(db).update(finding_id=finding_id, data=data)
    return SuccessResponse(data=result_dict, msg="更新管理发现成功")
