"""查询层值对象：把「筛选条件」与「第几页、每页多少」各自收敛成一个不可变值。

这个模块不连数据库、不读配置、不依赖 Web 框架，只回答两个问题：

- :class:`Query` —— 这份筛选条件要表达什么（一组按列名索引的 :class:`Condition`）；
- :class:`PageRequest` —— 第几页、每页多少、按什么排序。

数据访问基座（``app.core.base_crud.ReadOnlyCRUD``）负责把它们翻译成 SQL，
接口层负责把 HTTP 侧的分页参数适配成 :class:`PageRequest`。操作符是封闭集合
（:data:`QueryOp`），条件只能通过具名构造器产生，非法组合在构造点就失败——
「筛选没生效」不会拖到线上才出现。

归一化口径（三条，固定）：

1. ``None`` 与空串按「不筛选」丢弃；
2. 裸列表值按**集合包含**处理（``in``）；
3. 以 ``*_time`` 结尾、长度为 2 的列表按**闭区间**处理（``between``）。
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal, cast, get_args

from pydantic import BaseModel, Field
from sqlalchemy.sql.elements import ColumnElement

from app.core.base_schema import PageResultSchema, PaginationQueryParam

#: 封闭的操作符集合。拼错的操作符在类型检查阶段就红，运行时也抛 :class:`InvalidConditionError`。
QueryOp = Literal["eq", "like", "in", "between", "date", "month", "is_null", "not_null"]

#: 条件值的允许形状。区间用二元组、日期与月份用对应格式的字符串、集合包含用序列。
ConditionValue = str | int | float | bool | datetime | Sequence[str | int | datetime] | None

#: 全部合法操作符（运行时校验用）。从 :data:`QueryOp` 派生，两处不会各自漂移。
_QUERY_OPS: frozenset[str] = frozenset(get_args(QueryOp))

_DATE_FMT = "%Y-%m-%d"
_MONTH_FMT = "%Y-%m"

#: 排序项：``(字段名, "asc" | "desc")``。用元组而非 dict，值对象才真的是不可变的。
OrderItem = tuple[str, str]

#: 排序写法：字段名（升序）、``(字段, 方向)`` 二元组，或 ``[{"字段": "方向"}]`` 形式的映射。
SortSpec = str | OrderItem | Mapping[str, str]


class InvalidConditionError(ValueError):
    """筛选条件的操作符或值形状非法。

    这是代码里写死的声明出错（不是用户输入），所以就地抛出而不是静默降级：
    丢条件会让接口退化成全量返回，退化成等值会让结果悄悄收窄，两种都是错误的答案。

    Attributes:
        field: 出问题的字段名；未绑定字段时为空串。
        op: 出问题的操作符。
    """

    def __init__(self, field: str, op: str, detail: str) -> None:
        """记录字段名与操作符，并拼出可直接定位的消息。

        Args:
            field: 字段名；空串表示条件尚未绑定字段。
            op: 操作符原文。
            detail: 人类可读的失败原因。
        """
        self.field = field
        self.op = op
        prefix = f"字段 {field!r} 的筛选条件" if field else "筛选条件"
        super().__init__(f"{prefix} '{op}' 非法：{detail}")


@dataclass(frozen=True, slots=True)
class Condition:
    """单个筛选条件（操作符 + 值），只能通过具名构造器产生。

    Attributes:
        op: 封闭集合里的操作符，见 :data:`QueryOp`。
        value: 已按操作符校验过的值；判空类条件恒为 ``None``。
    """

    op: QueryOp
    value: ConditionValue

    def __post_init__(self) -> None:
        """校验「操作符 + 值」的合法组合，并把序列值冻结成元组。

        Raises:
            InvalidConditionError: 操作符不认识，或值形状与该操作符不相容。
        """
        object.__setattr__(self, "value", _frozen_value(self.op, self.value))
        _validate(self.op, self.value)

    # ── 具名构造器 ────────────────────────────────────────────────────

    @classmethod
    def eq(cls, value: str | int | float | bool) -> "Condition":
        """等值比较。

        Args:
            value: 标量值；判空请用 :meth:`is_null`。

        Returns:
            Condition: 操作符为 ``eq`` 的条件。
        """
        return cls._make("eq", value)

    @classmethod
    def like(cls, value: str) -> "Condition":
        """模糊匹配（两侧自动加 ``%``）。

        Args:
            value: 非空关键字。

        Returns:
            Condition: 操作符为 ``like`` 的条件。
        """
        return cls._make("like", value)

    @classmethod
    def in_(cls, values: Sequence[str | int]) -> "Condition":
        """集合包含；空集合语义为「永假」。

        Args:
            values: 候选值序列。

        Returns:
            Condition: 操作符为 ``in`` 的条件，值已冻结成元组。
        """
        return cls._make("in", tuple(values))

    @classmethod
    def between(cls, start: str | int | float | datetime, end: str | int | float | datetime) -> "Condition":
        """闭区间比较。

        Args:
            start: 区间下界（含）。
            end: 区间上界（含）。

        Returns:
            Condition: 操作符为 ``between`` 的条件。
        """
        return cls._make("between", (start, end))

    @classmethod
    def date(cls, value: str) -> "Condition":
        """按自然日筛选，对应 ``[当天 00:00, 次日 00:00)``。

        Args:
            value: ``YYYY-MM-DD`` 格式的日期字符串。

        Returns:
            Condition: 操作符为 ``date`` 的条件。
        """
        return cls._make("date", value)

    @classmethod
    def month(cls, value: str) -> "Condition":
        """按自然月筛选，对应 ``[当月 1 日, 次月 1 日)``。

        Args:
            value: ``YYYY-MM`` 格式的月份字符串。

        Returns:
            Condition: 操作符为 ``month`` 的条件。
        """
        return cls._make("month", value)

    @classmethod
    def is_null(cls) -> "Condition":
        """判空（``IS NULL``）。

        Returns:
            Condition: 操作符为 ``is_null`` 的条件。
        """
        return cls._make("is_null", None)

    @classmethod
    def not_null(cls) -> "Condition":
        """判非空（``IS NOT NULL``）。

        Returns:
            Condition: 操作符为 ``not_null`` 的条件。
        """
        return cls._make("not_null", None)

    @classmethod
    def _make(cls, op: QueryOp, value: ConditionValue, *, field: str = "") -> "Condition":
        """构造条件并把字段名带进异常消息。

        Args:
            op: 操作符。
            value: 条件值。
            field: 条件绑定的字段名，仅用于异常消息。

        Returns:
            Condition: 通过校验的条件。

        Raises:
            InvalidConditionError: 操作符或值形状非法。
        """
        _validate(op, value, field=field)
        return cls(op=op, value=value)

    def __str__(self) -> str:
        """返回 ``op`` / ``op(值)`` 形式的简短描述，便于日志与测试断言。"""
        return self.op if self.value is None else f"{self.op}({self.value!r})"


@dataclass(frozen=True, slots=True, eq=False)
class Query:
    """不变的筛选条件集合：按列名索引的 :class:`Condition` + 若干原始 SQL 条件。

    所有变换方法都返回新对象，原对象保持不变——这样调用方可以把关系型过滤、
    报文关键字之类的条件「取走」而不必退回可变字典。

    Attributes:
        conditions: 列名 → 条件，只读映射。
        raw: 不受 :class:`Condition` 约束的列级 SQL 条件，与结构化条件 AND 合并。
    """

    conditions: Mapping[str, Condition] = field(default_factory=lambda: MappingProxyType({}))
    raw: tuple[ColumnElement, ...] = ()

    # ── 构造 ──────────────────────────────────────────────────────────

    @classmethod
    def empty(cls) -> "Query":
        """返回不含任何条件的查询。

        Returns:
            Query: 空查询。
        """
        return cls()

    @classmethod
    def of(cls, model: BaseModel | None) -> "Query":
        """把查询模型归一成 :class:`Query`。

        归一化口径：``None`` 与空串丢弃；裸列表值转集合包含；以 ``*_time`` 结尾的
        二元列表转闭区间；字段声明了 ``q`` 标记则按声明的操作符解析（声明优先）。

        Args:
            model: 查询模型实例；``None`` 视为空查询。

        Returns:
            Query: 归一后的查询。

        Raises:
            InvalidConditionError: 声明的操作符不认识，或值与操作符不相容。
        """
        if model is None:
            return cls.empty()

        declared = type(model).model_fields
        conditions: dict[str, Condition] = {}
        for name, value in model.model_dump(exclude_none=True).items():
            if value is None or value == "":
                continue
            conditions[name] = _condition_of(name, value, declared.get(name))
        return cls(MappingProxyType(conditions))

    # ── 变换 ──────────────────────────────────────────────────────────

    def with_condition(self, name: str, condition: Condition) -> "Query":
        """追加（或覆盖）一个按列名索引的条件。

        Args:
            name: 列名。
            condition: 条件。

        Returns:
            Query: 新查询，原对象不变。
        """
        merged = dict(self.conditions)
        merged[name] = condition
        return replace(self, conditions=MappingProxyType(merged))

    def take(self, name: str) -> tuple["Query", ConditionValue | None]:
        """取走一个条件：返回「去掉它之后的新查询」与被取走的值。

        用于把关系型过滤、报文关键字这类条件从查询里摘出来单独处理。

        Args:
            name: 列名。

        Returns:
            tuple[Query, ConditionValue | None]: 新查询与被取走的值；条件不存在时值为 ``None``。
        """
        if name not in self.conditions:
            return self, None
        return self.without(name), self.conditions[name].value

    def without(self, *names: str) -> "Query":
        """去掉若干条件。

        Args:
            *names: 要去掉的列名；不存在的名字忽略。

        Returns:
            Query: 新查询，原对象不变。
        """
        if not any(name in self.conditions for name in names):
            return self
        remaining = {key: value for key, value in self.conditions.items() if key not in names}
        return replace(self, conditions=MappingProxyType(remaining))

    def merge_raw(self, raw: Sequence[ColumnElement]) -> "Query":
        """合并原始 SQL 条件（与结构化条件 AND，排在它们之后）。

        Args:
            raw: 列级表达式序列，不接受 JOIN 与聚合。

        Returns:
            Query: 新查询，原对象不变。
        """
        if not raw:
            return self
        return replace(self, raw=(*self.raw, *raw))

    # ── 读取 ──────────────────────────────────────────────────────────

    @property
    def is_empty(self) -> bool:
        """是否既没有结构化条件也没有原始条件。"""
        return not self.conditions and not self.raw

    def items(self) -> tuple[tuple[str, Condition], ...]:
        """按插入顺序返回 ``(列名, 条件)`` 对，便于逐条翻译成 SQL。"""
        return tuple(self.conditions.items())

    def __iter__(self) -> Iterator[tuple[str, Condition]]:
        """遍历 ``(列名, 条件)`` 对。"""
        return iter(self.conditions.items())

    def __len__(self) -> int:
        """返回结构化条件的条数（不含原始条件）。"""
        return len(self.conditions)

    def __bool__(self) -> bool:
        """是否有任意条件（结构化或原始）。

        必须显式声明：只有原始条件的查询在某些模板（如 ``Query.empty()`` 上接
        ``merge_raw``）里 ``len()`` 为 0，默认会按假值参与 ``query or Query.empty()``
        而被整份丢掉——实际后果是「按 ``status != deleted`` 查」静默变成「不筛选」。

        Returns:
            bool: 有任一条件为 ``True``。
        """
        return not self.is_empty


@dataclass(frozen=True, slots=True)
class PageRequest:
    """分页请求：页序号、每页条数、排序。偏移量只在这里换算一次。

    Attributes:
        page_no: 页码，从 1 开始。
        page_size: 每页条数。
        order_by: 排序项序列，空表示「调用方没指定排序」，交给业务默认排序。
    """

    page_no: int = 1
    page_size: int = 10
    order_by: tuple[OrderItem, ...] = ()

    def __post_init__(self) -> None:
        """校验页序号与每页条数。

        Raises:
            ValueError: 页码小于 1 或每页条数小于 1。
        """
        if self.page_no < 1:
            raise ValueError(f"页码必须大于等于 1，实际为 {self.page_no}")
        if self.page_size < 1:
            raise ValueError(f"每页条数必须大于等于 1，实际为 {self.page_size}")

    @classmethod
    def from_page_param(cls, param: PaginationQueryParam) -> "PageRequest":
        """从接口层分页参数适配出分页请求。

        Args:
            param: 接口层的分页查询参数（已由校验器把 ``order_by`` 解析成列表）。

        Returns:
            PageRequest: 分页值对象。
        """
        order_by = param.order_by
        return cls(
            page_no=param.page_no,
            page_size=param.page_size,
            order_by=_normalize_order(order_by),
        )

    def with_default_order(self, order_by: Sequence[str | OrderItem]) -> "PageRequest":
        """调用方没指定排序时套用业务默认排序。

        Args:
            order_by: 默认排序；字符串按升序解释。

        Returns:
            PageRequest: 调用方已指定排序时原样返回，否则返回套了默认排序的新对象。
        """
        if self.order_by:
            return self
        return replace(self, order_by=_normalize_order(order_by))

    @property
    def offset(self) -> int:
        """跳过多少行（``(page_no - 1) * page_size``）。"""
        return (self.page_no - 1) * self.page_size

    @property
    def limit(self) -> int:
        """本页最多返回多少行。"""
        return self.page_size

    def has_next(self, total: int) -> bool:
        """给定总数判断是否还有下一页。

        Args:
            total: 满足条件的总行数。

        Returns:
            bool: 是否还有下一页。
        """
        return self.offset + self.page_size < total

    def result[T](self, total: int, items: Sequence[T]) -> PageResultSchema[T]:
        """按本请求与总数组装分页响应。

        页码与 ``has_next`` 都由请求派生，不从偏移量反推，两者因此永远一致。

        Args:
            total: 满足条件的总行数。
            items: 当页数据。

        Returns:
            PageResultSchema: 统一分页结构。
        """
        return PageResultSchema(
            page_no=self.page_no,
            page_size=self.page_size,
            total=total,
            has_next=self.has_next(total),
            items=list(items),
        )


def q_field[T](op: QueryOp, *, default: T | None = None, description: str | None = None, **constraints: object) -> T:
    """声明一个带筛选操作符标记的查询字段，取代裸 ``json_schema_extra={"q": ...}``。

    ``json_schema_extra`` 的值是 ``dict[str, Any]``，写错操作符不会报错；这个 helper
    把操作符收进 :data:`QueryOp`，拼错在类型检查阶段就红。

    Args:
        op: 该字段的筛选操作符。
        default: 字段默认值。
        description: 字段说明。
        **constraints: 其它传给 ``Field`` 的约束（如 ``max_length``）。

    Returns:
        FieldInfo: 可直接作为 Pydantic 字段默认值的 ``Field`` 结果。
    """
    return cast(
        "T",
        Field(default=default, description=description, json_schema_extra={"q": op}, **constraints),
    )


def _frozen_value(op: str, value: ConditionValue) -> ConditionValue:
    """把序列类条件的值冻结成元组，让条件整体不可变。

    Args:
        op: 操作符。
        value: 原始条件值。

    Returns:
        ConditionValue: ``in`` / ``between`` 的序列值转元组，其余原样返回。
    """
    if op in ("in", "between") and isinstance(value, (list, tuple)):
        return tuple(value)
    return value


def _validate(op: str, value: ConditionValue, *, field: str = "") -> None:
    """校验「操作符 + 值」的合法组合。

    Args:
        op: 操作符原文。
        value: 条件值。
        field: 字段名，仅用于异常消息。

    Raises:
        InvalidConditionError: 操作符不认识，或值形状与该操作符不相容。
    """
    if op not in _QUERY_OPS:
        raise InvalidConditionError(field, op, f"操作符不在封闭集合内：{sorted(_QUERY_OPS)}")

    if op in ("is_null", "not_null"):
        if value is not None:
            raise InvalidConditionError(field, op, "判空条件不接受值")
        return

    if value is None:
        raise InvalidConditionError(field, op, "值不能为空，判空请用 is_null()")

    if op == "eq":
        # 只认标量：传进来一个映射/序列/模型，说明调用方把「按字段等值」的简写用错了
        # （例如把整个查询对象塞成 ``search={...}``）。这类错误必须在构造点炸，
        # 否则它会被当成「模型上没有这一列」而静默跳过，接口退化成全表返回。
        if not isinstance(value, (str, int, float, bool, datetime)):
            raise InvalidConditionError(field, op, "等值比较只接受标量，一组值请用 in_()")
        return

    if op == "like":
        if not isinstance(value, str) or not value.strip():
            raise InvalidConditionError(field, op, "模糊匹配只接受非空字符串")
        return

    if op == "in":
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise InvalidConditionError(field, op, "集合包含只接受序列（空序列表示永假）")
        return

    if op == "between":
        if isinstance(value, str) or not isinstance(value, (list, tuple)) or len(value) != 2:
            raise InvalidConditionError(field, op, "区间条件只接受二元组")
        if any(item is None for item in value):
            raise InvalidConditionError(field, op, "区间的两个端点都不能为空")
        return

    if op == "date":
        _parse_strict(value, _DATE_FMT, field=field, op=op, hint="YYYY-MM-DD")
        return

    _parse_strict(value, _MONTH_FMT, field=field, op=op, hint="YYYY-MM")


def _parse_strict(value: ConditionValue, fmt: str, *, field: str, op: str, hint: str) -> datetime:
    """按给定格式严格解析日期字符串，失败即抛带字段名的异常。

    Args:
        value: 待解析的值。
        fmt: ``strptime`` 格式串。
        field: 字段名，用于异常消息。
        op: 操作符，用于异常消息。
        hint: 人类可读的格式提示。

    Returns:
        datetime: 解析结果。

    Raises:
        InvalidConditionError: 值不是字符串或与格式不符。
    """
    if not isinstance(value, str):
        raise InvalidConditionError(field, op, f"只接受 {hint} 格式的字符串")
    try:
        return datetime.strptime(value, fmt)
    except ValueError:
        raise InvalidConditionError(field, op, f"格式应为 {hint}，实际为 {value!r}") from None


def _condition_of(name: str, value: object, declared: object) -> Condition:
    """把查询模型的单个字段归一成条件（声明优先，其次按形状推断）。

    Args:
        name: 字段名。
        value: 字段值（已排除 ``None``）。
        declared: 该字段的 ``FieldInfo``（可能不存在）。

    Returns:
        Condition: 归一后的条件。

    Raises:
        InvalidConditionError: 声明的操作符不认识，或值与操作符不相容。
    """
    extra = getattr(declared, "json_schema_extra", None)
    op = extra.get("q") if isinstance(extra, Mapping) else None
    if op is not None:
        return Condition._make(cast("QueryOp", op), cast("ConditionValue", value), field=name)

    if isinstance(value, (list, tuple)):
        if len(value) == 2 and name.endswith("_time"):
            return Condition._make("between", cast("ConditionValue", tuple(value)), field=name)
        return Condition._make("in", cast("Sequence[str | int]", value), field=name)

    return Condition._make("eq", cast("ConditionValue", value), field=name)


def _normalize_order(order_by: Sequence[SortSpec] | None) -> tuple[OrderItem, ...]:
    """把各种排序写法归一成 ``(字段名, 方向)`` 元组序列。

    Args:
        order_by: 字符串（按升序）、``(字段, 方向)`` 二元组，或 ``[{"字段": "方向"}]`` 形式的映射。

    Returns:
        tuple[OrderItem, ...]: 归一后的排序项；``None`` 与空序列返回空元组。

    Raises:
        ValueError: 出现无法解析的排序项。
    """
    items: list[OrderItem] = []
    for item in order_by or ():
        if isinstance(item, str):
            items.append((item, "asc"))
        elif isinstance(item, Mapping):
            items.extend((str(name), str(direction).lower()) for name, direction in item.items())
        elif isinstance(item, tuple) and len(item) == 2:
            items.append((str(item[0]), str(item[1]).lower()))
        else:
            raise ValueError(f"无法解析的排序项：{item!r}")
    return tuple(items)


def resolve_date_range(condition: Condition) -> tuple[datetime, datetime]:
    """把 ``date`` 条件换算成 ``[当天 00:00, 次日 00:00)``。

    Args:
        condition: 操作符为 ``date`` 的条件。

    Returns:
        tuple[datetime, datetime]: 左闭右开的时间范围。
    """
    start = _parse_strict(condition.value, _DATE_FMT, field="", op=condition.op, hint="YYYY-MM-DD")
    return start, start + timedelta(days=1)


def resolve_month_range(condition: Condition) -> tuple[datetime, datetime]:
    """把 ``month`` 条件换算成 ``[当月 1 日, 次月 1 日)``。

    Args:
        condition: 操作符为 ``month`` 的条件。

    Returns:
        tuple[datetime, datetime]: 左闭右开的时间范围。
    """
    start = _parse_strict(condition.value, _MONTH_FMT, field="", op=condition.op, hint="YYYY-MM")
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end
