"""提示词模板管理端接口（系统管理 → 提示词模板）。

三个口径：

1. **没有 update / delete**：版本是回滚凭据，只能「新建一版」再发布；要下线走 ``retire``，
   历史行永远查得到；
2. **发布 / 下线是动作而非字段**：状态转换集中在这两个接口里，页面不直接改 status；
3. **预览不落库**：编辑抽屉里随时可点，复用装配侧同一套渲染口径（``render_template``）。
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
    SystemPromptTemplateCreateSchema,
    SystemPromptTemplateOutSchema,
    SystemPromptTemplatePreviewOutSchema,
    SystemPromptTemplatePreviewSchema,
    SystemPromptTemplateQueryParam,
    SystemPromptTemplateReferenceOutSchema,
)
from .service import SystemPromptTemplateService, preview_template

SystemPromptTemplateRouter = APIRouter(
    route_class=ApiLogRoute, prefix="/prompt-templates", tags=["105-提示词模板"]
)


@SystemPromptTemplateRouter.get(
    "/list",
    summary="01-分页查询提示词模板版本",
    response_model=ResponseSchema[PageResultSchema[SystemPromptTemplateOutSchema]],
)
async def get_prompt_template_list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[SystemPromptTemplateQueryParam, Query()],
) -> JSONResponse:
    """分页查询模板版本（同 name 下版本大的在前）。"""
    result_dict = await SystemPromptTemplateService(db).page(
        PageRequest.from_page_param(page), search=search
    )
    return SuccessResponse(data=result_dict, msg="查询提示词模板成功")


@SystemPromptTemplateRouter.get(
    "/detail/{id}",
    summary="02-查询模板版本详情",
    response_model=ResponseSchema[SystemPromptTemplateOutSchema],
)
async def get_prompt_template_detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: Annotated[int, Path(description="模板版本ID", ge=1)],
) -> JSONResponse:
    """查询单个模板版本详情。"""
    result_dict = await SystemPromptTemplateService(db).detail(id=id)
    return SuccessResponse(data=result_dict, msg="获取模板版本详情成功")


@SystemPromptTemplateRouter.post(
    "/create",
    summary="03-新增模板版本（版本号自动递增，落库为 draft）",
    response_model=ResponseSchema[SystemPromptTemplateOutSchema],
)
async def create_prompt_template_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        data: Annotated[SystemPromptTemplateCreateSchema, Body(description="模板版本")],
) -> JSONResponse:
    """新增一个模板版本（版本号自动递增，落库为 draft）。"""
    result_dict = await SystemPromptTemplateService(db).create_version(data=data)
    return SuccessResponse(data=result_dict, msg="新增模板版本成功")


@SystemPromptTemplateRouter.post(
    "/publish/{id}",
    summary="04-发布指定版本（同名其余 active 版本自动降为 retired）",
    response_model=ResponseSchema[SystemPromptTemplateOutSchema],
)
async def publish_prompt_template_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: Annotated[int, Path(description="模板版本ID", ge=1)],
) -> JSONResponse:
    """发布指定版本，并让同名的其它 active 版本降为 retired。"""
    result_dict = await SystemPromptTemplateService(db).publish(id=id)
    return SuccessResponse(data=result_dict, msg="发布模板版本成功")


@SystemPromptTemplateRouter.post(
    "/retire/{id}",
    summary="05-下线已发布版本（被钉住或断了跟随者退路会被拒绝）",
    response_model=ResponseSchema[SystemPromptTemplateOutSchema],
)
async def retire_prompt_template_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: Annotated[int, Path(description="模板版本ID", ge=1)],
) -> JSONResponse:
    """下线已发布版本；被钉住或断了跟随者退路时拒绝并说明原因。"""
    result_dict = await SystemPromptTemplateService(db).retire(id=id)
    return SuccessResponse(data=result_dict, msg="下线模板版本成功")


@SystemPromptTemplateRouter.post(
    "/preview",
    summary="06-预览模板渲染结果（不落库）",
    response_model=ResponseSchema[SystemPromptTemplatePreviewOutSchema],
)
async def preview_prompt_template_controller(
        data: Annotated[SystemPromptTemplatePreviewSchema, Body(description="模板正文与变量")],
) -> JSONResponse:
    """预览未落库的模板正文，返回渲染结果与三类问题。"""
    result_dict = SystemPromptTemplatePreviewOutSchema(**preview_template(data.template, data.variables))
    return SuccessResponse(data=result_dict, msg="预览完成")


@SystemPromptTemplateRouter.get(
    "/references",
    summary="07-查询引用该模板名的智能体",
    response_model=ResponseSchema[list[SystemPromptTemplateReferenceOutSchema]],
)
async def get_prompt_template_references_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        name: Annotated[str, Query(description="模板名", min_length=1, max_length=100)],
) -> JSONResponse:
    """查询引用了该模板名的智能体（含停用行）。"""
    result_list = await SystemPromptTemplateService(db).references(name=name)
    return SuccessResponse(data=result_list, msg="查询模板引用成功")
