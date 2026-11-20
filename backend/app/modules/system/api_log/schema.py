from typing import Any

from pydantic import BaseModel, Field

from app.core.base_schema import BaseQueryParam, BaseSchema
from app.core.query import q_field
from app.modules.system.payload_filter import PAYLOAD_KEYWORD_MAX_LENGTH


class SystemApiLogCreateSchema(BaseModel):
    """审计写入模型（字段与 ApiLogRecord / SystemApiLogModel 保持一致）"""

    username: str = Field(default="anonymous", max_length=64, description="操作人")
    status: int = Field(default=0, ge=0, le=1, description="操作状态(0:成功 1:失败)")
    description: str | None = Field(default=None, description="操作名称/异常摘要")
    request_path: str = Field(..., max_length=255, description="请求路径")
    request_method: str = Field(..., max_length=10, description="请求方式")
    request_query: str | None = Field(default=None, description="查询字符串")
    request_payload: dict[str, Any] | None = Field(default=None, description="请求参数（JSON 结构）")
    response_code: int = Field(default=200, ge=100, le=599, description="响应状态码")
    response_json: Any = Field(default=None, description="响应报文（JSON 结构）")
    process_time: str | None = Field(default=None, max_length=20, description="处理耗时(毫秒)")
    request_ip: str | None = Field(default=None, max_length=50, description="请求IP")
    user_agent: str | None = Field(default=None, max_length=255, description="浏览器 UA")


class SystemApiLogOutSchema(BaseSchema):
    """接口审计日志列表响应（不返回请求/响应大字段，避免列表页数据量爆炸）"""

    username: str = Field(..., description="操作人")
    status: int = Field(default=0, description="操作状态(0:成功 1:失败)")
    description: str | None = Field(default=None, description="操作名称/异常摘要")
    request_path: str = Field(..., description="请求路径")
    request_method: str = Field(..., description="请求方式")
    response_code: int = Field(..., description="响应状态码")
    process_time: str | None = Field(default=None, description="处理耗时(毫秒)")
    request_ip: str | None = Field(default=None, description="请求IP")


class SystemApiLogDetailOutSchema(SystemApiLogOutSchema):
    """接口审计日志详情响应（含请求/响应报文；都是 JSON 结构，页面直接展开）"""

    request_query: str | None = Field(default=None, description="查询字符串")
    request_payload: dict[str, Any] | None = Field(default=None, description="请求参数（JSON）")
    response_json: Any = Field(default=None, description="响应报文（JSON）")
    user_agent: str | None = Field(default=None, description="浏览器 UA")


class SystemApiLogQueryParam(BaseQueryParam):
    """接口审计日志查询参数（``q`` 标记决定 CRUD 层比较方式）"""

    request_path: str | None = q_field("like", description="请求路径")
    request_method: str | None = q_field("eq", description="请求方式")
    username: str | None = q_field("like", description="操作人")
    status: int | None = q_field("eq", ge=0, le=1, description="操作状态(0:成功 1:失败)")
    response_code: int | None = q_field("eq", ge=100, le=599, description="响应状态码")
    request_ip: str | None = q_field("like", description="请求IP")
    # 报文关键字：不是列（JSONB 需 cast 成 text 再 ILIKE），故意不带 q，由 service 单独转条件
    request_body: str | None = Field(
        None, max_length=PAYLOAD_KEYWORD_MAX_LENGTH, description="请求体关键字（JSON 文本模糊，大小写不敏感）"
    )
    response_body: str | None = Field(
        None, max_length=PAYLOAD_KEYWORD_MAX_LENGTH, description="响应体关键字（JSON 文本模糊，大小写不敏感）"
    )


class SystemApiLogCleanSchema(BaseModel):
    """过期清理参数"""

    days: int = Field(default=90, ge=1, le=3650, description="保留天数，早于该天数的日志将被物理删除")
