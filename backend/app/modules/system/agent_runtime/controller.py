"""装配快照接口（系统管理 → 智能体配置页顶部的「运行时」块）。

两条口径：

1. **``GET`` 不重建**：它只把内存里的装配结果与库里的行摆在一起，页面首屏与轮询都走它；
2. **``POST /reload`` 是唯一的重建入口**：配置写接口只打标过期，真正的重建发生在这次
   独立请求里（上一个请求的事务此时已提交，装配侧读到的才是新行）。
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.response import ResponseSchema, SuccessResponse
from app.core.dependencies import db_getter
from app.core.router_class import ApiLogRoute

from .schema import AgentRuntimeOutSchema
from .service import AgentRuntimeService

AgentRuntimeRouter = APIRouter(route_class=ApiLogRoute, prefix="/agent-runtime", tags=["107-智能体装配"])


@AgentRuntimeRouter.get(
    "",
    summary="01-查看当前装配快照（不触发重建）",
    response_model=ResponseSchema[AgentRuntimeOutSchema],
)
async def get_agent_runtime_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
) -> JSONResponse:
    """查看当前装配快照（只读内存，不触发重建）。"""
    result_dict = await AgentRuntimeService(db).snapshot()
    return SuccessResponse(data=result_dict, msg="获取装配快照成功")


@AgentRuntimeRouter.post(
    "/reload",
    summary="02-按当前配置重建全部智能体",
    response_model=ResponseSchema[AgentRuntimeOutSchema],
)
async def reload_agent_runtime_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
) -> JSONResponse:
    """按当前配置重建全部智能体，并返回重建后的快照。"""
    result_dict = await AgentRuntimeService(db).reload()
    return SuccessResponse(data=result_dict, msg="智能体重载成功")
