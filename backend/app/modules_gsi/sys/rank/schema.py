"""GSI 职级出入参 Schema。"""

from pydantic import BaseModel, ConfigDict, Field

from app.core.query import q_field


class SbpSysRankOutSchema(BaseModel):
    """职级输出。"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="职级ID")
    rank_code: str = Field(..., description="职级编码")
    rank_name: str = Field(..., description="职级名称")
    sort_no: int = Field(..., description="排序号")
    status: str = Field(..., description="状态：1启用 0停用")
    deleted: int = Field(..., description="逻辑删除：0否 1是")


class SbpSysRankQueryParam(BaseModel):
    """职级查询参数。"""

    rank_code: str | None = q_field("eq", description="职级编码")
    rank_name: str | None = q_field("like", description="职级名称")
    status: str | None = q_field("eq", description="状态：1启用 0停用")
    deleted: int | None = q_field("eq", description="逻辑删除：0否 1是")
