"""智能体配置管理端接口（系统管理 → 智能体配置）。

两条口径：

1. **没有 delete**：停用（``enabled=false``）就是下线，记录保留下来当排障凭据；
2. **保存后页面要调 ``POST /system/agent-runtime/reload``**：写接口只把装配快照打标过期，
   真正重建放在那次独立请求里（写事务提交之后），否则装配侧会读到旧行。
"""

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
    SystemAgentConfigCreateSchema,
    SystemAgentConfigOutSchema,
    SystemAgentConfigQueryParam,
    SystemAgentConfigUpdateSchema,
)
from .service import SystemAgentConfigService

SystemAgentConfigRouter = APIRouter(route_class=ApiLogRoute, prefix="/agent-configs", tags=["106-智能体配置"])


@SystemAgentConfigRouter.get(
    "/list",
    summary="01-分页查询智能体配置",
    response_model=ResponseSchema[PageResultSchema[SystemAgentConfigOutSchema]],
)
async def get_agent_config_list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[SystemAgentConfigQueryParam, Query()],
) -> JSONResponse:
    """分页查询智能体配置（按排序号升序，与装配侧取数顺序一致）。"""
    result_dict = await SystemAgentConfigService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询智能体配置成功")


@SystemAgentConfigRouter.get(
    "/detail/{id}",
    summary="02-查询智能体配置详情",
    response_model=ResponseSchema[SystemAgentConfigOutSchema],
)
async def get_agent_config_detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: Annotated[int, Path(description="智能体配置ID", ge=1)],
) -> JSONResponse:
    """查询单条智能体配置。"""
    result_dict = await SystemAgentConfigService(db).detail(id=id)
    return SuccessResponse(data=result_dict, msg="获取智能体配置详情成功")


@SystemAgentConfigRouter.post(
    "/create",
    summary="03-新增智能体配置（键唯一、引用当场校验）",
    response_model=ResponseSchema[SystemAgentConfigOutSchema],
)
async def create_agent_config_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        data: Annotated[SystemAgentConfigCreateSchema, Body(description="智能体配置")],
) -> JSONResponse:
    """新增智能体配置；调用键唯一，模型与模板引用当场校验。"""
    result_dict = await SystemAgentConfigService(db).create(data=data)
    return SuccessResponse(data=result_dict, msg="新增智能体配置成功")


@SystemAgentConfigRouter.put(
    "/update/{id}",
    summary="04-更新智能体配置（停用默认行需同时取消默认标记）",
    response_model=ResponseSchema[SystemAgentConfigOutSchema],
)
async def update_agent_config_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: Annotated[int, Path(description="智能体配置ID", ge=1)],
        data: Annotated[SystemAgentConfigUpdateSchema, Body(description="智能体配置（只传要改的字段）")],
) -> JSONResponse:
    """更新智能体配置；停用默认行需在同一请求里同时取消默认标记。"""
    result_dict = await SystemAgentConfigService(db).update(id=id, data=data)
    return SuccessResponse(data=result_dict, msg="更新智能体配置成功")
