"""回调台账管理端接口（语音质检 → 回调台账只读列表与详情，不提供重推 / 删除）。"""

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
    VoiceQcCallbackLedgerDetailOutSchema,
    VoiceQcCallbackLedgerOutSchema,
    VoiceQcCallbackLedgerQueryParam,
)
from .service import VoiceQcCallbackLedgerService

VoiceQcCallbackLedgerRouter = APIRouter(
    route_class=ApiLogRoute, prefix="/callback-ledgers", tags=["语音质检回调台账"]
)


@VoiceQcCallbackLedgerRouter.get(
    "/list",
    summary="01-分页查询回调台账",
    response_model=ResponseSchema[PageResultSchema[VoiceQcCallbackLedgerOutSchema]],
)
async def get_callback_ledger_list_controller(
    db: Annotated[AsyncSession, Depends(db_getter)],
    page: Annotated[PaginationQueryParam, Depends()],
    search: Annotated[VoiceQcCallbackLedgerQueryParam, Query()],
) -> JSONResponse:
    """分页查询出站回调台账（支持任务 / 回调类型 / 状态 / 目标 URL / 开始时间范围筛选）。"""
    result_dict = await VoiceQcCallbackLedgerService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询回调台账成功")


@VoiceQcCallbackLedgerRouter.get(
    "/detail/{ledger_id}",
    summary="02-查询回调台账详情",
    response_model=ResponseSchema[VoiceQcCallbackLedgerDetailOutSchema],
)
async def get_callback_ledger_detail_controller(
    db: Annotated[AsyncSession, Depends(db_getter)],
    ledger_id: Annotated[int, Path(description="回调台账行 ID", ge=1)],
) -> JSONResponse:
    """查询单次回调尝试详情（含请求体、响应体 / 原文与同 job 全部 attempt 序列）。"""
    result_dict = await VoiceQcCallbackLedgerService(db).detail(ledger_id=ledger_id)
    return SuccessResponse(data=result_dict, msg="获取回调台账详情成功")
