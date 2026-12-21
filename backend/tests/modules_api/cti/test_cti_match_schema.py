"""``/v1/tickets/cti/match`` 请求 / 响应契约模型单测。

只钉外部形状：请求仅两字段且严格拒收多余字段、``request_id`` 长度与空白边界
（原样回显不裁剪）、``problem`` 校验交由匹配服务（模型层保留原值）、响应唯一形状
``{request_id, matches:[{info_id, percent}]}`` 与前导零保留。
"""

import pytest
from pydantic import ValidationError

from app.modules_api.cti.cti_match.schema import (
    INVALID_PARAMETERS_MESSAGE,
    REQUEST_ID_MAX_LENGTH,
    CtiMatchItem,
    CtiMatchRequest,
    CtiMatchResponse,
)


def test_request_accepts_only_two_fields_and_preserves_raw_values() -> None:
    """合法请求只含两字段，首尾空白原样保留（去空白只用于校验，不裁剪输出）。"""
    model = CtiMatchRequest.model_validate({"request_id": " req-1 ", "problem": " VPN 连接失败 "})

    assert model.model_dump() == {"request_id": " req-1 ", "problem": " VPN 连接失败 "}
    assert CtiMatchRequest.model_config["extra"] == "forbid"
    assert set(CtiMatchRequest.model_fields) == {"request_id", "problem"}


def test_request_rejects_extra_fields() -> None:
    """多余字段整单拒收（extra=forbid），不静默忽略。"""
    with pytest.raises(ValidationError) as exc_info:
        CtiMatchRequest.model_validate({"request_id": "req-1", "problem": "VPN 连接失败", "user_id": "u-1"})

    error = exc_info.value.errors()[0]
    assert error["type"] == "extra_forbidden"
    assert error["loc"] == ("user_id",)
    assert error["msg"] == "Extra inputs are not permitted"


@pytest.mark.parametrize(
    "request_payload",
    [
        {"request_id": 123, "problem": "VPN 连接失败"},
        {"request_id": None, "problem": "VPN 连接失败"},
        {"request_id": "req-1", "problem": 123},
        {"request_id": "req-1", "problem": None},
        {"request_id": "req-1", "problem": ["VPN 连接失败"]},
    ],
)
def test_request_rejects_wrong_field_types(request_payload: dict[str, object]) -> None:
    """两字段均须为字符串，数字 / null / 数组一律拒绝。"""
    with pytest.raises(ValidationError):
        CtiMatchRequest.model_validate(request_payload)


def test_request_rejects_missing_fields() -> None:
    """缺少任一字段即拒绝。"""
    for partial in ({"request_id": "req-1"}, {"problem": "VPN 连接失败"}):
        with pytest.raises(ValidationError) as exc_info:
            CtiMatchRequest.model_validate(partial)
        assert exc_info.value.errors()[0]["type"] == "missing"


def test_request_id_accepts_boundary_128_characters() -> None:
    """``request_id`` 上限 128 字符：恰好 128 接受且原样保留。"""
    value = "r" * 128

    model = CtiMatchRequest.model_validate({"request_id": value, "problem": "VPN 连接失败"})

    assert REQUEST_ID_MAX_LENGTH == 128
    assert model.request_id == value


def test_request_id_rejects_129_characters_without_truncation() -> None:
    """``request_id`` 超过 128 拒绝，错误文案与统一提示一致。"""
    with pytest.raises(ValidationError) as exc_info:
        CtiMatchRequest.model_validate({"request_id": "r" * 129, "problem": "VPN 连接失败"})

    error = exc_info.value.errors()[0]
    assert error["loc"] == ("request_id",)
    assert INVALID_PARAMETERS_MESSAGE in error["msg"]


@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_request_id_rejects_blank_values(value: str) -> None:
    """``request_id`` 去首尾空白后为空即拒绝。"""
    with pytest.raises(ValidationError) as exc_info:
        CtiMatchRequest.model_validate({"request_id": value, "problem": "VPN 连接失败"})

    error = exc_info.value.errors()[0]
    assert error["loc"] == ("request_id",)
    assert INVALID_PARAMETERS_MESSAGE in error["msg"]


@pytest.mark.parametrize("problem", ["", "   ", "问" * 2001])
def test_problem_validation_is_deferred_to_match_service(problem: str) -> None:
    """``problem`` 的 1–2000 码点校验在服务层完成：模型层放行且不改写原值。"""
    model = CtiMatchRequest.model_validate({"request_id": "req-1", "problem": problem})

    assert model.problem == problem


def test_match_item_accepts_percent_boundaries_and_keeps_leading_zeros() -> None:
    """``percent`` 取 0–100 整型边界，``info_id`` 原样保留前导零。"""
    for percent in (0, 60, 100):
        match = CtiMatchItem.model_validate({"info_id": "001", "percent": percent})
        assert match.model_dump() == {"info_id": "001", "percent": percent}

    for invalid in (-1, 101):
        with pytest.raises(ValidationError):
            CtiMatchItem.model_validate({"info_id": "001", "percent": invalid})


def test_response_dumps_exact_shape_with_empty_matches() -> None:
    """响应唯一形状 ``{request_id, matches}``；无命中时 ``matches`` 为空数组。"""
    empty = CtiMatchResponse(request_id="req-1", matches=[])

    assert empty.model_dump(mode="json") == {"request_id": "req-1", "matches": []}
    assert set(CtiMatchResponse.model_fields) == {"request_id", "matches"}
    assert set(CtiMatchItem.model_fields) == {"info_id", "percent"}

    full = CtiMatchResponse(
        request_id="req-2",
        matches=[CtiMatchItem(info_id="001", percent=100), CtiMatchItem(info_id="002", percent=60)],
    )
    assert full.model_dump(mode="json") == {
        "request_id": "req-2",
        "matches": [{"info_id": "001", "percent": 100}, {"info_id": "002", "percent": 60}],
    }
