"""数据访问基座：只读基类承载全部查询能力，可写基类在它之上追加写方法。

拓扑见 ADR-0002：

- :class:`ReadOnlyCRUD` —— 查询、分页、计数。GSI 业务表直接继承它，于是「只读」成为
  类型层面的事实：那些资源的 CRUD 上没有 ``create`` / ``update`` / ``delete``。
- :class:`CRUDBase` —— 继承只读基类之后才追加写方法，管理端自有域使用。

查询语义只有一处实现：筛选条件统一是 :class:`app.core.query.Query`；``raw_filters``
是留给 JSONB 路径过滤等方言写法的开口（列级表达式，不接 JOIN 与聚合），排在结构化
条件之后，两者 AND。``**kwargs`` 只是「按字段等值」的简写，入口即归一成 ``Query``。
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import wraps
from typing import Any, Concatenate, TypeVar, cast, overload

from fastapi import status
from pydantic import BaseModel
from sqlalchemy import Select, asc, delete, desc, false, func, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Result
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, joinedload, load_only, selectinload
from sqlalchemy.orm.strategy_options import LoaderOption
from sqlalchemy.sql.elements import ColumnElement

from app.core.base_model import ModelMixin
from app.core.base_schema import PageResultSchema
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.query import Condition, PageRequest, Query, resolve_date_range, resolve_month_range

OutSchemaType = TypeVar("OutSchemaType", bound=BaseModel)

#: 关系预加载描述：字符串（``"user"`` / ``"user.dept"``）或已组装的加载选项。
RelationSpec = str | LoaderOption


def _sql_errors[**P, R](
    method: Callable[Concatenate[Any, P], Awaitable[R]],
) -> Callable[Concatenate[Any, P], Awaitable[R]]:
    """DB 异常统一出口：记日志后原样上抛，**不**包 CustomException。

    包起来会把唯一约束冲突压成同一个 500；全局 handler 要按异常类型映射
    （IntegrityError → 409 等）。方法名取自函数本身，避免手写字面量错配。

    ``ParamSpec`` 让被装饰方法的签名原样透出：``@wraps`` 只改运行时属性，没有它
    ``page()`` / ``get()`` / ``get_or_404()`` 在外层看全是 ``Any``，IDE 与类型检查器
    都提示不出参数。

    Args:
        method: 被装饰的 CRUD 方法，第一个参数是 CRUD 实例。

    Returns:
        Callable[Concatenate[Any, P], Awaitable[R]]: 签名不变、只在异常时补日志的包装函数。
    """

    @wraps(method)
    async def wrapper(self: Any, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await method(self, *args, **kwargs)
        except SQLAlchemyError:
            logger.exception("CRUD {} 失败：model={}", method.__name__, self.model.__name__)
            raise

    return wrapper


class ReadOnlyCRUD[ModelType: DeclarativeBase]:
    """查询、分页、计数——查询语义的唯一实现。

    ``Query`` 的条件按列名翻译成列级条件，列名不在模型上就跳过（``BaseQueryParam``
    无条件继承 ``updated_time``，而台账类表没有该列：按时间范围过滤应「不筛选」而非 500）。

    Attributes:
        model: 该 CRUD 操作的 ORM 模型。
        db: 异步会话；事务边界在 HTTP 层，这里只读或 flush，不 commit。
    """

    def __init__(self, model: type[ModelType], db: AsyncSession) -> None:
        """绑定模型与会话。

        Args:
            model: ORM 模型类。
            db: 异步会话。
        """
        self.model = model
        self.db = db

    # ── 查询 ──────────────────────────────────────────────────────────

    @_sql_errors
    async def get(
        self,
        *,
        query: Query | None = None,
        with_relations: Sequence[RelationSpec] | None = None,
        **kwargs: object,
    ) -> ModelType | None:
        """单条查询：按条件返回第一条记录，未找到返回 None。

        Args:
            query: 结构化筛选条件。
            with_relations: 需要预加载的关系（字符串或加载选项）。
            **kwargs: 按字段等值的简写，如 ``get(id=1)``。

        Returns:
            ModelType | None: 命中的记录或 ``None``。
        """
        conditions = self._where(self._merge_query(query, kwargs))
        sql = select(self.model).where(*conditions)
        for opt in self._loader_options(with_relations):
            sql = sql.options(opt)
        result: Result = await self.db.execute(sql)
        return result.scalars().first()

    @overload
    async def get_or_404(
        self,
        id: int | str | None = None,
        *,
        msg: str = ...,
        with_relations: Sequence[RelationSpec] | None = None,
        query: Query | None = None,
        **kwargs: object,
    ) -> ModelType: ...

    @overload
    async def get_or_404(
        self,
        id: int | str | None = None,
        *,
        msg: str = ...,
        out_schema: type[OutSchemaType],
        with_relations: Sequence[RelationSpec] | None = None,
        query: Query | None = None,
        **kwargs: object,
    ) -> OutSchemaType: ...

    async def get_or_404(
        self,
        id: int | str | None = None,
        *,
        msg: str = "该数据不存在",
        out_schema: type[OutSchemaType] | None = None,
        with_relations: Sequence[RelationSpec] | None = None,
        query: Query | None = None,
        **kwargs: object,
    ) -> ModelType | OutSchemaType:
        """单条查询，未找到时抛 404；给了 ``out_schema`` 就顺手转成出参模型。

        Args:
            id: 主键的快捷入参，可与其它条件叠加。
            msg: 未命中的错误消息。
            out_schema: 出参模型；给出时返回值已转换。
            with_relations: 需要预加载的关系。
            query: 结构化筛选条件。
            **kwargs: 按字段等值的简写。

        Returns:
            ModelType | OutSchemaType: 命中的记录，或按 ``out_schema`` 转换后的出参。

        Raises:
            CustomException: 未命中，状态码 404。
        """
        if id is not None:
            kwargs["id"] = id
        obj = await self.get(query=query, with_relations=with_relations, **kwargs)
        if not obj:
            # docstring 承诺 404，而 CustomException 旧默认值是 500；这里显式钉住语义
            raise CustomException(msg=msg, status_code=status.HTTP_404_NOT_FOUND)
        return out_schema.model_validate(obj) if out_schema else obj

    @_sql_errors
    async def exists(
        self,
        query: Query | None = None,
        *,
        raw_filters: Sequence[ColumnElement] | None = None,
        **kwargs: object,
    ) -> bool:
        """判断满足条件的记录是否存在（内部走 COUNT，不加载行数据）。

        Args:
            query: 结构化筛选条件。
            raw_filters: 原始 SQL 条件。
            **kwargs: 按字段等值的简写。

        Returns:
            bool: 是否存在。
        """
        return await self.count(query, raw_filters=raw_filters, **kwargs) > 0

    @_sql_errors
    async def count(
        self,
        query: Query | None = None,
        *,
        raw_filters: Sequence[ColumnElement] | None = None,
        **kwargs: object,
    ) -> int:
        """统计满足条件的记录行数。

        Args:
            query: 结构化筛选条件。
            raw_filters: 原始 SQL 条件，排在结构化条件之后。
            **kwargs: 按字段等值的简写。

        Returns:
            int: 满足条件的行数。
        """
        conditions = self._where(self._merge_query(query, kwargs), raw_filters)
        count_sql = select(func.count()).select_from(self.model).where(*conditions)
        result: Result = await self.db.execute(count_sql)
        return int(result.scalar() or 0)

    @_sql_errors
    async def get_list(
        self,
        query: Query | None = None,
        *,
        order_by: Sequence[tuple[str, str]] | None = None,
        with_relations: Sequence[RelationSpec] | None = None,
        load_columns: Sequence[object] | None = None,
        limit: int | None = None,
        raw_filters: Sequence[ColumnElement] | None = None,
        **kwargs: object,
    ) -> Sequence[ModelType]:
        """不分页列表查询。

        Args:
            query: 结构化筛选条件。
            order_by: 排序项 ``(字段名, 方向)``；为空或全部非法时按主键升序。
            with_relations: 需要预加载的关系。
            load_columns: 只取需要的列（``load_only``）。
            limit: 最多返回多少行。
            raw_filters: 原始 SQL 条件。
            **kwargs: 按字段等值的简写。

        Returns:
            Sequence[ModelType]: 命中的记录列表。
        """
        conditions = self._where(self._merge_query(query, kwargs), raw_filters)
        sql = select(self.model).where(*conditions).order_by(*self._parse_order(order_by or ()))
        if limit is not None:
            sql = sql.limit(limit)
        if load_columns:
            sql = sql.options(load_only(*load_columns))
        for opt in self._loader_options(with_relations):
            sql = sql.options(opt)
        result: Result = await self.db.execute(sql)
        return result.scalars().all()

    @_sql_errors
    async def page(
        self,
        page: PageRequest,
        *,
        query: Query | None = None,
        out_schema: type[OutSchemaType] | None = None,
        with_relations: Sequence[RelationSpec] | None = None,
        load_columns: Sequence[object] | None = None,
        raw_filters: Sequence[ColumnElement] | None = None,
        **kwargs: object,
    ) -> PageResultSchema[OutSchemaType] | PageResultSchema:
        """分页查询：先 COUNT 总数再取当页，返回统一分页结构。

        Args:
            page: 分页请求（页码、每页条数、排序）；偏移量由它换算，调用方不再手算。
            query: 结构化筛选条件。
            out_schema: 出参模型；给出时当页数据会逐条转换。
            with_relations: 需要预加载的关系。
            load_columns: 只取需要的列（``load_only``）。
            raw_filters: 原始 SQL 条件。
            **kwargs: 按字段等值的简写。

        Returns:
            PageResultSchema: 页码与 ``has_next`` 由请求与总数派生。
        """
        conditions = self._where(self._merge_query(query, kwargs), raw_filters)

        count_sql = select(func.count()).select_from(self.model).where(*conditions)
        total = int((await self.db.execute(count_sql)).scalar() or 0)

        data_sql = select(self.model).where(*conditions)
        if load_columns:
            data_sql = data_sql.options(load_only(*load_columns))
        for opt in self._loader_options(with_relations):
            data_sql = data_sql.options(opt)

        result: Result = await self.db.execute(
            data_sql.order_by(*self._parse_order(page.order_by)).offset(page.offset).limit(page.limit)
        )
        objs = result.scalars().all()
        items = [out_schema.model_validate(obj) for obj in objs] if out_schema else list(objs)
        return page.result(total, items)

    @_sql_errors
    async def fetch_rows(
        self,
        *,
        data_sql: Select,
        count_sql: Select,
        page: PageRequest,
    ) -> tuple[list[dict[str, Any]], int]:
        """联表分页取数，返回「当页 dict 列表 + 总数」。

        只负责执行语句，不构造输出模型：联表结果的有效性判定属于业务口径，
        留在各模块 service，避免同一口径散落在多个 crud 里。

        Args:
            data_sql: 已带 WHERE / ORDER BY 的取数语句。
            count_sql: 与 ``data_sql`` 同口径的计数语句。
            page: 分页请求，偏移量与条数由它换算。

        Returns:
            tuple[list[dict[str, Any]], int]: 当页行（dict）与总数。
        """
        total = int((await self.db.execute(count_sql)).scalar() or 0)
        result = await self.db.execute(data_sql.offset(page.offset).limit(page.limit))
        return [dict(row) for row in result.mappings().all()], total

    # ── 条件与排序 ────────────────────────────────────────────────────

    def _where(
        self,
        query: Query,
        raw_filters: Sequence[ColumnElement] | None = None,
    ) -> list[ColumnElement]:
        """把 ``Query`` 与原始条件翻译成 WHERE 条件列表。

        Args:
            query: 结构化筛选条件。
            raw_filters: 原始 SQL 条件，排在结构化条件之后。

        Returns:
            list[ColumnElement]: 可交给 ``.where(*conditions)`` 的条件列表。
        """
        conditions: list[ColumnElement] = []
        for name, condition in query.items():
            if not hasattr(self.model, name):
                # ``BaseQueryParam`` 无条件继承了 ``updated_time``，而台账类表（nonce /
                # idempotency / request_log / auth_cache / parse_result / eval_case）没有该列：
                # 前端一传时间范围这里就 AttributeError → 500。字段不存在即跳过，按「不筛选」处理。
                logger.debug("查询字段 {} 不在模型 {} 上，已忽略", name, self.model.__name__)
                continue
            conditions.extend(self._condition_sql(getattr(self.model, name), condition))
        conditions.extend(query.raw)
        conditions.extend(raw_filters or [])
        return conditions

    @staticmethod
    def _condition_sql(column: ColumnElement, condition: Condition) -> list[ColumnElement]:
        """单个条件 → 列级 SQL 条件。

        值形状已在 :class:`app.core.query.Condition` 里校验过，这里只负责翻译。

        Args:
            column: 目标列。
            condition: 已校验的条件。

        Returns:
            list[ColumnElement]: 该条件对应的列级表达式（区间与日期会展开成两条）。
        """
        op = condition.op

        if op == "is_null":
            return [column.is_(None)]
        if op == "not_null":
            return [column.isnot(None)]
        if op == "eq":
            return [column == condition.value]
        if op == "like":
            return [column.like(f"%{condition.value}%")]
        if op == "in":
            values = tuple(condition.value or ())
            return [column.in_(values)] if values else [false()]
        if op == "between":
            start, end = cast("tuple[object, object]", condition.value)
            return [column.between(start, end)]
        if op == "date":
            start, end = resolve_date_range(condition)
            return [column >= start, column < end]
        start, end = resolve_month_range(condition)
        return [column >= start, column < end]

    def _parse_order(self, order_by: Sequence[tuple[str, str]]) -> list[ColumnElement]:
        """排序项 → SQLAlchemy order_by 子句。

        非法字段直接跳过（前端传错排序字段不应 500）；全部无效时退回**全部主键升序**，
        确保分页结果始终有序，且复合主键表也能稳定分页。

        Args:
            order_by: ``(字段名, 方向)`` 序列。

        Returns:
            list[ColumnElement]: 排序子句；空输入或全非法时为主键升序。
        """
        columns: list[ColumnElement] = []
        for field_name, direction in order_by:
            if field_name not in self.model.__table__.columns:
                continue
            column = getattr(self.model, field_name)
            columns.append(desc(column) if str(direction).lower() == "desc" else asc(column))
        return columns or self._primary_key_order()

    def _primary_key_order(self) -> list[ColumnElement]:
        """按全部主键升序——复合主键也只靠主键就能定序。"""
        return [column.asc() for column in self.model.__table__.primary_key.columns]

    def _merge_query(self, query: Query | None, kwargs: Mapping[str, object]) -> Query:
        """把「按字段等值」的简写合并进结构化查询。

        Args:
            query: 结构化筛选条件，可为 ``None``。
            kwargs: 字段名 → 值；``None`` 与空串按「不筛选」丢弃。

        Returns:
            Query: 合并后的查询；结构化条件在前，简写在后的字段上覆盖同名条件。
        """
        merged = query or Query.empty()
        for name, value in kwargs.items():
            if value is None or value == "":
                continue
            condition = value if isinstance(value, Condition) else Condition.eq(cast("str | int | float | bool", value))
            merged = merged.with_condition(name, condition)
        return merged

    def _loader_options(self, with_relations: Sequence[RelationSpec] | None = None) -> list[LoaderOption]:
        """将关系预加载描述转为 SQLAlchemy loading options。

        - ``"user"`` → joinedload（一对一/多对一）或 selectinload（一对多/多对多）
        - ``"user.dept"`` → 嵌套加载（通过 ``.options()`` 链式组合）
        - 已组装的加载选项 → 原样追加

        自动为 created_by / updated_by 添加 joinedload（列表页都要展示审计人，避免 N+1）。

        Args:
            with_relations: 关系预加载描述。

        Returns:
            list[LoaderOption]: 可直接交给 ``.options(*options)`` 的加载选项。
        """
        options: list[LoaderOption] = []
        mapper = sa_inspect(self.model)
        processed_attrs: set[str] = set()

        for opt in with_relations or ():
            if not isinstance(opt, str):
                options.append(opt)
                continue

            parts = opt.split(".")
            if len(parts) == 1:
                attr_name = parts[0]
                if attr_name in processed_attrs:
                    continue  # 跳过同层重复名称
                processed_attrs.add(attr_name)
                if not hasattr(self.model, attr_name):
                    continue  # 非模型属性，忽略
                prop = mapper.relationships.get(attr_name)
                if prop is None:
                    continue  # 列属性不支持 eager loading，忽略
                attr = getattr(self.model, attr_name)
                # 一对一/多对一用 joinedload（一条 SQL 完成），一对多/多对多用 selectinload（N+1 → 2 条 SQL）
                options.append(selectinload(attr) if prop.uselist else joinedload(attr))
                continue

            full_path = ".".join(parts)
            if full_path in processed_attrs:
                continue  # 跳过完全相同的嵌套路径
            processed_attrs.add(full_path)
            current_model = self.model
            current_mapper = mapper
            current_option: LoaderOption | None = None
            for part in parts:
                if not hasattr(current_model, part):
                    break
                attr = getattr(current_model, part)
                prop = current_mapper.relationships.get(part)
                if prop is None:
                    break  # 非关系属性中断链
                loader = selectinload(attr) if prop.uselist else joinedload(attr)
                # 嵌套加载通过 .options() 链式组合
                current_option = loader if current_option is None else current_option.options(loader)
                current_model = prop.mapper.class_
                current_mapper = sa_inspect(current_model)
            if current_option is not None:
                options.append(current_option)

        # 自动预加载审计关系：常见列表页都要展示创建人/更新人，统一处理避免 N+1
        for audit_attr in ("created_by", "updated_by"):
            if audit_attr in processed_attrs or audit_attr not in mapper.relationships:
                continue
            if hasattr(self.model, audit_attr):
                options.append(joinedload(getattr(self.model, audit_attr)))

        return options


class CRUDBase[ModelType: ModelMixin, CreateSchemaType: BaseModel, UpdateSchemaType: BaseModel](ReadOnlyCRUD[ModelType]):
    """事务边界在 HTTP 层（db_getter 有 session.begin()），CRUD 只 flush 不 commit。

    CRUD 层只自动填充 created_id/updated_id，不按这些字段过滤数据。
    数据权限由 Service 层负责 —— Service 层忘记过滤 = 越权风险。
    """

    def _get_pk_col(self) -> ColumnElement:
        """获取模型的主键列。delete/set 批量操作共用。"""
        mapper = sa_inspect(self.model)
        pk_cols = list(mapper.primary_key)
        if not pk_cols:
            raise CustomException(msg="模型缺少主键")
        if len(pk_cols) > 1:
            raise CustomException(msg="暂不支持复合主键操作")
        return pk_cols[0]

    async def _with_audit_relations(self, obj: ModelType) -> ModelType:
        """回读 created_by / updated_by：列表页都要展示审计人，写完统一补齐避免 N+1。"""
        relationships = getattr(sa_inspect(self.model), "relationships", {})
        options = [joinedload(getattr(self.model, name)) for name in ("created_by", "updated_by") if name in relationships]
        if not options:
            return obj
        result = await self.db.execute(select(self.model).options(*options).where(self._get_pk_col() == obj.id))
        return result.scalar_one()

    # ── 写入 ──────────────────────────────────────────────────────────

    @_sql_errors
    async def create(self, data: CreateSchemaType | dict[str, Any]) -> ModelType:
        """新增一条记录并返回（Schema 走 ``exclude_none``，已 flush + refresh）。"""
        obj_dict = data.model_dump(exclude_none=True) if isinstance(data, BaseModel) else cast("dict[str, Any]", data)
        obj = self.model(**obj_dict)

        self.db.add(obj)
        await self.db.flush()
        await self.db.refresh(obj)
        return await self._with_audit_relations(obj)

    @_sql_errors
    async def update(self, id: int, data: UpdateSchemaType | dict[str, Any]) -> ModelType:
        """按主键更新（Schema 走 ``exclude_unset + exclude_none``，只动调用方传入的字段）。"""
        obj_dict = (
            data.model_dump(exclude_unset=True, exclude_none=True, exclude={"id"})
            if isinstance(data, BaseModel)
            else cast("dict[str, Any]", data)
        )
        obj = await self.get(id=id)
        if not obj:
            raise CustomException(msg="更新对象不存在", status_code=status.HTTP_400_BAD_REQUEST)

        for key, value in obj_dict.items():
            if hasattr(obj, key):
                setattr(obj, key, value)

        await self.db.flush()
        await self.db.refresh(obj)
        return await self._with_audit_relations(obj)

    @_sql_errors
    async def delete(self, ids: list[int]) -> None:
        """按主键批量物理删除——不可恢复；需要留痕由业务自己写墓碑（见 ``ModelMixin``）。"""
        pk = self._get_pk_col()
        await self.db.execute(delete(self.model).where(pk.in_(ids)))
        await self.db.flush()

    @_sql_errors
    async def delete_by_conditions(self, *conditions: ColumnElement) -> int:
        """按条件批量物理删除，返回删除行数（日志/台账过期清理用）。"""
        if not conditions:
            raise CustomException(msg="条件删除失败，删除条件不能为空")
        result = await self.db.execute(delete(self.model).where(*conditions))
        await self.db.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    @_sql_errors
    async def set(self, ids: list[int], **kwargs) -> None:
        """按主键批量更新指定字段（UPDATE ... SET field=value）。"""
        pk = self._get_pk_col()
        sql = update(self.model).where(pk.in_(ids)).values(**kwargs)
        await self.db.execute(sql)
        await self.db.flush()
