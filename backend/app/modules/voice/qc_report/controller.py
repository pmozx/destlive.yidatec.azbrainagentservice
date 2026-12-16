"""单通报告管理端接口（语音质检 → 单通报告列表与详情）。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.response import ResponseSchema, SuccessResponse
from app.core.base_schema import PageResultSchema, PaginationQueryParam
from app.core.dependencies import db_getter
from app.core.query import PageRequest
from app.core.router_class import ApiLogRoute

from .schema import (
    VoiceQcReportDetailOutSchema,
    VoiceQcReportListItemOutSchema,
    VoiceQcReportQueryParam,
)
from .service import VoiceQcReportService

VoiceQcReportRouter = APIRouter(route_class=ApiLogRoute, prefix="/qc-reports", tags=["语音质检单通报告"])


@VoiceQcReportRouter.get(
    "/list",
    summary="01-分页查询单通报告",
    response_model=ResponseSchema[PageResultSchema[VoiceQcReportListItemOutSchema]],
)
async def get_qc_report_list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[VoiceQcReportQueryParam, Query()],
) -> JSONResponse:
    """分页查询单通报告（支持团队 / 时间范围 / 等级筛选）。"""
    result_dict = await VoiceQcReportService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询单通报告成功")


@VoiceQcReportRouter.get(
    "/detail/{report_id}",
    summary="02-查询单通报告详情",
    response_model=ResponseSchema[VoiceQcReportDetailOutSchema],
)
async def get_qc_report_detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        report_id: Annotated[str, Path(description="报告业务 ID", min_length=1)],
) -> JSONResponse:
    """查询单通报告详情（无子单按 Interaction 构造工单摘要，无有效评分标不计绩效）。"""
    result_dict = await VoiceQcReportService(db).detail(report_id=report_id)
    return SuccessResponse(data=result_dict, msg="获取单通报告详情成功")
