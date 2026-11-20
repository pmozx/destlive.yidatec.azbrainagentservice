"""GSI 受众团队出入参 Schema。"""

from pydantic import BaseModel, ConfigDict, Field

from app.core.query import q_field


class SbpSysAudienceTeamOutSchema(BaseModel):
    """受众团队输出。"""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="受众团队ID")
    group_code: str = Field(..., description="团队编码")
    group_name: str = Field(..., description="团队名称")
    audience_team: str | None = Field(default=None, description="受众团队标识")
    leader_name: str = Field(default="", description="负责人姓名（字符串快照，不是 user_id）")
    status: str = Field(..., description="状态：1启用 0停用")
    remark: str = Field(default="", description="备注")
    deleted: int = Field(..., description="逻辑删除：0否 1是")


class SbpSysAudienceTeamQueryParam(BaseModel):
    """受众团队查询参数。"""

    group_code: str | None = q_field("eq", description="团队编码")
    group_name: str | None = q_field("like", description="团队名称")
    audience_team: str | None = q_field("eq", description="受众团队标识")
    leader_name: str | None = q_field("like", description="负责人姓名")
    status: str | None = q_field("eq", description="状态：1启用 0停用")
    deleted: int | None = q_field("eq", description="逻辑删除：0否 1是")
