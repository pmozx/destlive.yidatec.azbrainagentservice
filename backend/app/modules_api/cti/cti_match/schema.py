"""`/v1/tickets/cti/match` 契约接口的请求 / 响应 Schema（严格两字段 + 唯一响应形状）。"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: 请求编号允许的最大长度（按原始字符数判定，超长不截断）
REQUEST_ID_MAX_LENGTH = 128

#: 请求编号或问题描述不合法时的统一提示（与匹配服务校验文案一致）
INVALID_PARAMETERS_MESSAGE = "请检查请求编号和问题描述"


class CtiMatchRequest(BaseModel):
    """接口 01 入站匹配请求体：只接受 ``request_id`` 与 ``problem``，多余字段直接拒收。"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(
        description="请求编号：去首尾空白后非空且不超过 128 个字符，原样回显",
    )
    problem: str = Field(
        description="座席输入的问题描述：由匹配服务校验去首尾空白后 1–2000 个 Unicode 码点",
    )

    @field_validator("request_id")
    @classmethod
    def _check_request_id(cls, value: str) -> str:
        """请求编号去首尾空白后不得为空，且原始长度不超过 128。"""
        if not value.strip() or len(value) > REQUEST_ID_MAX_LENGTH:
            raise ValueError(INVALID_PARAMETERS_MESSAGE)
        return value


class CtiMatchItem(BaseModel):
    """单条匹配结果：目录编号（原样保留前导零）与 0–100 的整型匹配度。"""

    info_id: str = Field(description="目录条目编号，原样保留字符串与前导零")
    percent: int = Field(ge=0, le=100, description="匹配度百分比（0–100 的整数）")


class CtiMatchResponse(BaseModel):
    """接口 01 成功响应体：唯一形状 ``{request_id, matches}``。"""

    request_id: str = Field(description="请求编号，原样回显")
    matches: list[CtiMatchItem] = Field(
        description="按匹配度降序、同分 info_id 升序排列的候选；无命中或空目录为空数组",
    )
