"""首页统计 Controller：管理端只读汇总（一次刷新取全页数据）。

路由前缀 ``/kb/home-stats``；整组接口挂 ``ApiLogRoute`` 自动留痕。首页是只读看板，
不提供任何写入口——它展示的每个数字都来自别的业务表，在这里落一张「统计快照」只会
制造第二份事实。

**为什么是一个端点而不是六个**：页面一次刷新需要指标、趋势、分布与最近记录，拆成多个
请求后，各段数据来自不同事务时点，看到的数字互相不自洽（例如「知识总量」比分类合计小）。
一个响应 = 同一事务快照。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.response import ResponseSchema, SuccessResponse
from app.core.dependencies import db_getter
from app.core.router_class import ApiLogRoute

from .schema import KbHomeStatsOutSchema, KbHomeStatsQueryParam
from .service import KbHomeStatsService

KbHomeStatsRouter = APIRouter(route_class=ApiLogRoute, prefix="/home-stats", tags=["208-首页统计"])


@KbHomeStatsRouter.get(
    "",
    summary="01-查询首页统计",
    response_model=ResponseSchema[KbHomeStatsOutSchema],
)
async def get_home_stats_controller(
    db: Annotated[AsyncSession, Depends(db_getter)],
    search: Annotated[KbHomeStatsQueryParam, Query()],
) -> JSONResponse:
    """知识平台首页：指标条、按天趋势、分类与步骤分布、待处理与最近记录。"""
    result = await KbHomeStatsService(db).overview(search)
    return SuccessResponse(data=result, msg="查询首页统计成功")
