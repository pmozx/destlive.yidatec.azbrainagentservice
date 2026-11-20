"""查询值对象的公开接口：归一化口径、构造器校验、不可变换形、分页换算。

这一层是整条查询线最高的接缝——纯函数、无 IO、无数据库会话。用例只断言
「给定输入得到什么结果」，不碰内部如何翻译成 SQL；后面 45 个文件的机械改动
都以这组断言为裁判。
"""

from datetime import datetime

import pytest
from pydantic import BaseModel, Field

from app.core.base_schema import PaginationQueryParam
from app.core.query import (
    Condition,
    InvalidConditionError,
    PageRequest,
    Query,
    q_field,
    resolve_date_range,
    resolve_month_range,
)


class _TimeRangeQuery(BaseModel):
    """模拟 ``BaseQueryParam``：时间字段是无标记的二元列表。"""

    created_time: list[str] | None = None
    updated_time: list[str] | None = None


class _DeclaredQuery(BaseModel):
    """模拟业务查询模型：``q`` 标记决定比较方式。"""

    id: int | None = q_field("eq", default=None, description="主键")
    title: str | None = q_field("like", default=None, description="标题")
    status: list[str] | None = None


# ── 归一化口径 ────────────────────────────────────────────────────────


def test_none_and_blank_values_are_dropped() -> None:
    """空值与空串按「不筛选」丢弃，与两套旧基座的行为一致。"""
    query = Query.of(_DeclaredQuery(id=None, title=""))

    assert query.is_empty
    assert dict(query.items()) == {}


def test_plain_list_becomes_set_membership() -> None:
    """裸列表值按集合包含处理——「一组值」的显然含义就是集合包含。"""
    query = Query.of(_DeclaredQuery(status=["draft", "published"]))

    assert query.conditions["status"] == Condition.in_(["draft", "published"])


def test_two_element_time_list_becomes_closed_interval() -> None:
    """以 ``*_time`` 结尾的二元列表按闭区间处理。"""
    query = Query.of(_TimeRangeQuery(created_time=["2026-01-01 00:00:00", "2026-01-02 00:00:00"]))

    assert query.conditions["created_time"] == Condition.between(
        "2026-01-01 00:00:00", "2026-01-02 00:00:00"
    )


def test_declared_operator_wins_over_shape_inference() -> None:
    """声明了操作符的字段按声明解析：``title`` 是模糊、``id`` 是等值。"""
    query = Query.of(_DeclaredQuery(id=7, title="合同"))

    assert query.conditions["id"] == Condition.eq(7)
    assert query.conditions["title"] == Condition.like("合同")


def test_empty_model_normalises_to_empty_query() -> None:
    """``None`` 与「全空字段」都归一成空查询。"""
    assert Query.of(None).is_empty
    assert Query.of(_DeclaredQuery()).is_empty


# ── 构造器校验 ────────────────────────────────────────────────────────


def test_between_rejects_none_endpoint() -> None:
    """区间的两个端点都不能为空。"""
    with pytest.raises(InvalidConditionError):
        Condition.between(None, None)  # type: ignore[arg-type]


def test_declared_between_rejects_non_pair_value() -> None:
    """声明成区间却给了三元组：在归一化这一步就抛，带字段名。"""

    class _DeclaredBetween(BaseModel):
        created_time: list[str] | None = q_field("between", default=None)

    with pytest.raises(InvalidConditionError) as excinfo:
        Query.of(_DeclaredBetween(created_time=["a", "b", "c"]))

    assert excinfo.value.field == "created_time"


@pytest.mark.parametrize("value", ["2026/01/01", "2026-13-01", "20260101", ""])
def test_date_rejects_malformed_values(value: str) -> None:
    """日期只接受 ``YYYY-MM-DD``，其余格式在构造点抛异常。"""
    with pytest.raises(InvalidConditionError):
        Condition.date(value)


@pytest.mark.parametrize("value", ["2026/01", "2026-13", "2026-01-01", ""])
def test_month_rejects_malformed_values(value: str) -> None:
    """月份只接受 ``YYYY-MM``。"""
    with pytest.raises(InvalidConditionError):
        Condition.month(value)


def test_like_rejects_blank_keyword() -> None:
    """空关键字会让 ``LIKE '%%'`` 匹配全表，等于静默失效，构造点直接拒绝。"""
    with pytest.raises(InvalidConditionError):
        Condition.like("  ")


def test_eq_rejects_sequence_value() -> None:
    """等值比较只接标量；一组值必须显式声明成集合包含。"""
    with pytest.raises(InvalidConditionError):
        Condition.eq(["a", "b"])  # type: ignore[arg-type]


def test_is_null_rejects_value() -> None:
    """判空条件不接受值。"""
    with pytest.raises(InvalidConditionError):
        Condition("is_null", 1)  # type: ignore[arg-type]


def test_unknown_operator_raises_with_field_name() -> None:
    """写错的操作符带上字段名抛出，排障不必靠猜。"""

    class _Typo(BaseModel):
        status: str | None = Field(default=None, json_schema_extra={"q": "gte"})

    with pytest.raises(InvalidConditionError) as excinfo:
        Query.of(_Typo(status="draft"))

    assert "status" in str(excinfo.value)
    assert excinfo.value.field == "status"


def test_empty_membership_is_kept_as_never_true() -> None:
    """空集合语义为「永假」，因此它是一条真实条件，不是「不筛选」。"""
    query = Query.of(_DeclaredQuery(status=[]))

    assert query.conditions["status"] == Condition.in_([])
    assert not query.is_empty


# ── 不可变换形 ────────────────────────────────────────────────────────


def test_take_returns_new_query_and_keeps_original_intact() -> None:
    """取走条件返回新对象与被取走的值，原对象不变。"""
    query = Query.of(_DeclaredQuery(id=7, title="合同"))

    remaining, taken = query.take("title")

    assert taken == "合同"
    assert "title" not in remaining.conditions
    assert "title" in query.conditions


def test_take_missing_condition_is_no_op() -> None:
    """取走不存在的条件：原样返回同一个查询，值为 ``None``。"""
    query = Query.of(_DeclaredQuery(id=7))

    remaining, taken = query.take("title")

    assert taken is None
    assert remaining is query


def test_without_removes_named_conditions_only() -> None:
    """去掉若干条件后原对象仍持有它们。"""
    query = Query.of(_DeclaredQuery(id=7, title="合同", status=["draft"]))

    remaining = query.without("id", "status")

    assert dict(remaining.items()) == {"title": Condition.like("合同")}
    assert len(query) == 3


def test_with_condition_replaces_by_column_name() -> None:
    """同名条件按列名覆盖，不产生第二条。"""
    query = Query.of(_DeclaredQuery(status=["draft"]))

    updated = query.with_condition("status", Condition.eq("published"))

    assert updated.conditions["status"] == Condition.eq("published")
    assert query.conditions["status"] == Condition.in_(["draft"])


def test_merge_raw_appends_original_conditions() -> None:
    """原始条件按传入顺序追加，``is_empty`` 因此变为假。"""
    raw = [object(), object()]  # 列级表达式只被持有，不会被本模块解释

    query = Query.empty().merge_raw(raw)  # type: ignore[arg-type]

    assert len(query.raw) == 2
    assert not query.is_empty
    assert Query.empty().merge_raw([]).is_empty


def test_raw_only_query_is_truthy() -> None:
    """只有原始条件的查询必须为真值：``query or Query.empty()`` 不能把它整份丢掉。

    ``len()`` 只数结构化条件，靠它取真假会让「换传原始条件」静默变成「不筛选」——
    已删会话的 ``status != deleted`` 就是这样被丢掉的。
    """
    raw_only = Query.empty().merge_raw([object()])  # type: ignore[arg-type]

    assert bool(raw_only) is True
    assert bool(Query.empty()) is False
    assert (raw_only or Query.empty()) is raw_only
    assert len(raw_only) == 0, "``len()`` 仍只数结构化条件，真值由 ``is_empty`` 决定"


# ── 日期与月份换算 ────────────────────────────────────────────────────


def test_date_range_is_half_open_day() -> None:
    """``date`` 条件换算成 ``[当天 00:00, 次日 00:00)``。"""
    start, end = resolve_date_range(Condition.date("2026-01-31"))

    assert start == datetime(2026, 1, 31)
    assert end == datetime(2026, 2, 1)


def test_month_range_crosses_year_boundary() -> None:
    """``month`` 条件换算成 ``[当月 1 日, 次月 1 日)``，跨年不出错。"""
    start, end = resolve_month_range(Condition.month("2026-12"))

    assert start == datetime(2026, 12, 1)
    assert end == datetime(2027, 1, 1)


# ── 分页值对象 ────────────────────────────────────────────────────────


def test_offset_and_limit_are_derived_once() -> None:
    """偏移量只在值对象内部换算：第 3 页每页 20 条 → 跳过 40 行。"""
    page = PageRequest(page_no=3, page_size=20)

    assert page.offset == 40
    assert page.limit == 20


def test_has_next_is_false_on_last_full_page() -> None:
    """末页恰好装满时不报「还有下一页」。"""
    page = PageRequest(page_no=2, page_size=10)

    assert page.has_next(20) is False
    assert page.has_next(21) is True


def test_result_page_no_comes_from_request_not_offset() -> None:
    """响应里的页码由请求派生，与 ``has_next`` 一致。"""
    page = PageRequest(page_no=3, page_size=5)

    result = page.result(total=12, items=["a"])

    assert (result.page_no, result.page_size, result.total, result.has_next) == (3, 5, 12, False)


@pytest.mark.parametrize(("page_no", "page_size"), [(0, 10), (1, 0)])
def test_page_request_rejects_invalid_shape(page_no: int, page_size: int) -> None:
    """页码与每页条数必须为正。"""
    with pytest.raises(ValueError):
        PageRequest(page_no=page_no, page_size=page_size)


def test_from_page_param_normalises_order_by() -> None:
    """接口层的 ``[{字段: 方向}]`` 归一成不可变的二元元组序列。"""
    page = PageRequest.from_page_param(
        PaginationQueryParam(page_no=2, page_size=5, order_by=[{"sort_no": "ASC"}, {"id": "desc"}])
    )

    assert page.order_by == (("sort_no", "asc"), ("id", "desc"))


def test_from_page_param_keeps_missing_order_empty() -> None:
    """调用方没传排序时保持空，让业务默认排序有机会生效。"""
    page = PageRequest.from_page_param(PaginationQueryParam())

    assert page.order_by == ()


def test_with_default_order_only_fills_the_gap() -> None:
    """业务默认排序只在调用方没指定时套用。"""
    unspecified = PageRequest(page_no=1, page_size=10)
    specified = PageRequest(page_no=1, page_size=10, order_by=(("created_time", "desc"),))

    assert unspecified.with_default_order(["sort_no", "id"]).order_by == (("sort_no", "asc"), ("id", "asc"))
    assert specified.with_default_order(["sort_no"]).order_by == (("created_time", "desc"),)


# ── 声明侧 helper ─────────────────────────────────────────────────────


def test_q_field_marks_operator_for_query_of() -> None:
    """``q_field`` 产出的字段标记能被归一化读到——它是 ``json_schema_extra`` 的类型化替身。"""

    class _WithHelper(BaseModel):
        name: str | None = q_field("like", default=None, max_length=32, description="名称")

    query = Query.of(_WithHelper(name="合同"))

    assert query.conditions["name"] == Condition.like("合同")


def test_q_field_rejects_operator_outside_literal_at_runtime() -> None:
    """即使绕过类型检查传入拼错的操作符，归一化时也会带字段名抛出。"""

    class _WithTypo(BaseModel):
        name: str | None = q_field("lkie", default=None)  # type: ignore[arg-type]

    with pytest.raises(InvalidConditionError):
        Query.of(_WithTypo(name="合同"))


def test_query_op_literal_stays_closed() -> None:
    """封闭操作符集合不被顺手放宽：新增操作符必须先改类型声明。"""
    from app.core.query import QueryOp

    assert set(QueryOp.__args__) == {"eq", "like", "in", "between", "date", "month", "is_null", "not_null"}
