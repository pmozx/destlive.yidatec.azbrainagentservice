"""GSI 只读资源的声明表：一条声明生成服务与路由。

## 两种形状

- **原表直出**（在下方的 ``READ_ONLY_RESOURCES`` 里）：查询语义就是 ``ReadOnlyCRUD``
  的直调，没有联表、没有逐行加工。声明一行，``build_router()`` 生成 ``/list`` 与
  ``/detail/{id}`` 两个端点；资源目录只剩 ``model.py``、``schema.py`` 与一句话的
  ``__init__.py`` 三个文件——列映射要裁掉契约未授权的列，出参 ``description`` 是业务
  话术，这两件事无法生成。
- **加工资源**（留在资源目录里手写四件套）：开始需要自己的 CRUD 方法——联表、按用户
  反查、建树、规则解析。``sys/org``、``sys/org_member``、``sys/audience_team_member``、
  ``sys/user``、``km/doc_publication``、``faq/faq_publication`` 属于这一类。

判据是**「这张表的查询语义是否仍只是 ``ReadOnlyCRUD`` 的直调」**，与端点数量无关：
``faq/faq_publication`` 只有 1 个端点，但逐行解析生效规则，属加工资源。

把资源搬出本表只有这一个条件；反过来，加工资源若退化回原表直出，应当搬回来。

## 为什么字段里不留钩子

``pk`` 直接存 ``Annotated[int, Path(description="职级ID", ge=1)]`` 这样的现成对象——
FastAPI 要的就是它，工厂只搬运不解释。一旦允许钩子，加工资源那套又会从后门长回来。

**本模块不能加 ``from __future__ import annotations``**：端点参数注解里写的是
``resource.query_param`` 这样的运行时表达式，一旦延迟求值就解析不到闭包里的 ``resource``。

**本模块有两个 ``Query``**：FastAPI 的查询标记与 ``app/core/query.py`` 的结构化筛选条件。
后者只能以 ``QuerySpec`` 别名出现——直接 ``from app.core.query import Query`` 会静默覆盖
FastAPI 那个，端点参数退化成请求体，只有 OpenAPI 快照测试会发现。
"""

from dataclasses import dataclass
from functools import cache
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.response import ResponseSchema, SuccessResponse
from app.core.base_schema import PageResultSchema, PaginationQueryParam
from app.core.dependencies import db_getter
from app.core.query import PageRequest
from app.core.query import (
    Query as QuerySpec,
)  # 项目自己的 Query 与 FastAPI 同名，必须分开
from app.core.router_class import ApiLogRoute
from app.modules_gsi.base import SbpBase, SbpReadCRUD
from app.modules_gsi.faq.faq.model import SbpFaqModel
from app.modules_gsi.faq.faq.schema import SbpFaqOutSchema, SbpFaqQueryParam
from app.modules_gsi.faq.faq_record.model import SbpFaqRecordModel
from app.modules_gsi.faq.faq_record.schema import (
    SbpFaqRecordDetailOutSchema,
    SbpFaqRecordOutSchema,
    SbpFaqRecordQueryParam,
)
from app.modules_gsi.km.doc.model import SbpKmDocModel
from app.modules_gsi.km.doc.schema import SbpKmDocOutSchema, SbpKmDocQueryParam
from app.modules_gsi.km.doc_record.model import SbpKmDocRecordModel
from app.modules_gsi.km.doc_record.schema import (
    SbpKmDocRecordDetailOutSchema,
    SbpKmDocRecordOutSchema,
    SbpKmDocRecordQueryParam,
)
from app.modules_gsi.sys.audience_team.model import SbpSysAudienceTeamModel
from app.modules_gsi.sys.audience_team.schema import (
    SbpSysAudienceTeamOutSchema,
    SbpSysAudienceTeamQueryParam,
)
from app.modules_gsi.sys.rank.model import SbpSysRankModel
from app.modules_gsi.sys.rank.schema import SbpSysRankOutSchema, SbpSysRankQueryParam


@dataclass(frozen=True, slots=True)
class SbpResource:
    """一条「原表直出」资源的声明：查哪张表、暴露成什么样。

    ``path`` 是路由前缀（``sys/doc-record`` 这种带连字符的写法与目录名不同，必须显式写）；
    ``label`` 进 summary 与成功 msg；``tag`` 进 OpenAPI 分组，它与 ``label`` **不是**同一
    段文字（``faq/record`` 的 tag 是「211-FAQ生效快照」而 label 是「FAQ审批快照」）；
    ``pk`` 是 detail 路径参数的现成注解对象，静态类型上只能表达成 ``object``。
    """

    path: str
    label: str
    tag: str
    pk: object
    model: type[SbpBase]
    out_schema: type[BaseModel]
    query_param: type[BaseModel]
    not_found: str
    detail_schema: type[BaseModel] | None = None
    order: tuple[str | tuple[str, str], ...] = ("id",)


READ_ONLY_RESOURCES: tuple[SbpResource, ...] = (
    SbpResource(
        path="sys/audience-team",
        label="GSI受众团队",
        tag="203-GSI受众团队",
        pk=Annotated[int, Path(description="受众团队ID", ge=1)],
        model=SbpSysAudienceTeamModel,
        out_schema=SbpSysAudienceTeamOutSchema,
        query_param=SbpSysAudienceTeamQueryParam,
        not_found="GSI 受众团队不存在",
    ),
    SbpResource(
        path="sys/rank",
        label="GSI职级",
        tag="212-GSI职级",
        pk=Annotated[int, Path(description="职级ID", ge=1)],
        model=SbpSysRankModel,
        out_schema=SbpSysRankOutSchema,
        query_param=SbpSysRankQueryParam,
        not_found="GSI 职级不存在",
        order=("sort_no", "id"),
    ),
    SbpResource(
        path="km/doc",
        label="GSI知识文档",
        tag="206-GSI知识文档",
        pk=Annotated[str, Path(description="知识主键", min_length=1, max_length=64)],
        model=SbpKmDocModel,
        out_schema=SbpKmDocOutSchema,
        query_param=SbpKmDocQueryParam,
        not_found="GSI 知识文档不存在",
    ),
    SbpResource(
        path="km/doc-record",
        label="GSI知识生效快照",
        tag="208-GSI知识生效快照",
        pk=Annotated[str, Path(description="快照主键", min_length=1, max_length=64)],
        model=SbpKmDocRecordModel,
        out_schema=SbpKmDocRecordOutSchema,
        query_param=SbpKmDocRecordQueryParam,
        not_found="GSI 知识生效快照不存在",
        detail_schema=SbpKmDocRecordDetailOutSchema,
        order=(("created_at", "desc"),),
    ),
    SbpResource(
        path="faq",
        label="FAQ主记录",
        tag="209-FAQ主记录",
        pk=Annotated[str, Path(description="FAQ 主键", min_length=1, max_length=64)],
        model=SbpFaqModel,
        out_schema=SbpFaqOutSchema,
        query_param=SbpFaqQueryParam,
        not_found="GSI FAQ 不存在",
    ),
    SbpResource(
        path="faq/record",
        label="FAQ审批快照",
        tag="211-FAQ生效快照",
        pk=Annotated[str, Path(description="快照主键", min_length=1, max_length=64)],
        model=SbpFaqRecordModel,
        out_schema=SbpFaqRecordOutSchema,
        query_param=SbpFaqRecordQueryParam,
        not_found="GSI FAQ 审批快照不存在",
        detail_schema=SbpFaqRecordDetailOutSchema,
    ),
)


@cache
def _crud_class(model: type[SbpBase]) -> type[SbpReadCRUD]:
    """为一张表造出 ``SbpReadCRUD`` 子类。

    与手写的 ``class SbpFaqCRUD(SbpReadCRUD[SbpFaqModel]): model = SbpFaqModel`` 等价
    ——那 11 行除了类名没有信息量。按模型缓存，避免每个请求都造一个类。

    Args:
        model: 表模型。

    Returns:
        type[SbpReadCRUD]: 只读数据访问类，类型上没有 create / update / delete。
    """
    return type(f"{model.__name__}CRUD", (SbpReadCRUD,), {"model": model})


def _crud_for(model: type[SbpBase], db: AsyncSession) -> SbpReadCRUD[SbpBase]:
    """为一张表造出绑定会话的只读数据访问实例。

    Args:
        model: 表模型。
        db: 异步会话。

    Returns:
        SbpReadCRUD[SbpBase]: 只读数据访问实例。
    """
    return _crud_class(model)(db)


class SbpReadService:
    """原表直出资源的只读服务：查询语义全部来自 ``ReadOnlyCRUD``，本类只做参数装配。"""

    def __init__(self, resource: SbpResource, db: AsyncSession) -> None:
        """绑定声明与会话。

        Args:
            resource: 资源声明，决定查哪张表、出参用哪个 schema、默认怎么排。
            db: 异步会话。
        """
        self.resource = resource
        self.crud = _crud_for(resource.model, db)

    async def page(
        self, page: PageRequest, search: BaseModel | None = None
    ) -> PageResultSchema[BaseModel]:
        """分页查询；调用方没给排序时用资源声明的默认排序。

        Args:
            page: 分页请求，偏移量由它换算，调用方不再手算。
            search: 已由 FastAPI 从查询串构造的筛选参数，``None`` 表示不过滤。
        """
        return await self.crud.page(
            page.with_default_order(list(self.resource.order)),
            query=QuerySpec.of(search),
            out_schema=self.resource.out_schema,
        )

    async def detail(self, id: int | str) -> BaseModel:
        """按主键取一条，不存在时抛 404 业务错误。

        Args:
            id: 主键；具体是整数还是字符串由资源声明的 ``pk`` 决定。
        """
        return await self.crud.get_or_404(
            id=id,
            msg=self.resource.not_found,
            out_schema=self.resource.detail_schema or self.resource.out_schema,
        )


def build_router(resource: SbpResource) -> APIRouter:
    """按声明生成只读路由：``/list`` 与 ``/detail/{id}``。

    Args:
        resource: 资源声明。

    Returns:
        APIRouter: 可直接交给 ``include_router`` 的路由对象。
    """
    router = APIRouter(
        route_class=ApiLogRoute,
        prefix=f"/{resource.path}",
        tags=[resource.tag],
    )
    detail_schema = resource.detail_schema or resource.out_schema

    @router.get(
        "/list",
        summary=f"01-分页查询{resource.label}",
        response_model=ResponseSchema[PageResultSchema[resource.out_schema]],
    )
    async def list_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        page: Annotated[PaginationQueryParam, Depends()],
        search: Annotated[resource.query_param, Query()],
    ) -> JSONResponse:
        """分页查询列表。"""
        result = await SbpReadService(resource, db).page(
            PageRequest.from_page_param(page), search=search
        )
        return SuccessResponse(data=result, msg=f"查询{resource.label}成功")

    @router.get(
        "/detail/{id}",
        summary=f"02-查询{resource.label}详情",
        response_model=ResponseSchema[detail_schema],
    )
    async def detail_controller(
        db: Annotated[AsyncSession, Depends(db_getter)],
        id: resource.pk,
    ) -> JSONResponse:
        """按主键查询详情。"""
        result = await SbpReadService(resource, db).detail(id=id)
        return SuccessResponse(data=result, msg=f"获取{resource.label}详情成功")

    return router


#: 声明式资源的路由，按 ``READ_ONLY_RESOURCES`` 的顺序。路径之间没有前缀包含关系，
#: 挂载顺序不影响匹配。
DECLARED_ROUTERS: tuple[APIRouter, ...] = tuple(
    build_router(resource) for resource in READ_ONLY_RESOURCES
)
