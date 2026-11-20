"""GSI 业务模块 ``sys``：组织、组织成员、受众团队、受众团队成员、用户档案、职级。

``audience_team`` 与 ``rank`` 是原表直出资源，CRUD 与服务由
``app/modules_gsi/resources.py`` 的声明表生成，这里只导出模型与 schema。
"""

from .audience_team import (
    SbpSysAudienceTeamModel,
    SbpSysAudienceTeamOutSchema,
    SbpSysAudienceTeamQueryParam,
)
from .audience_team_member import (
    SbpSysAudienceTeamMemberCRUD,
    SbpSysAudienceTeamMemberModel,
    SbpSysAudienceTeamMemberOutSchema,
    SbpSysAudienceTeamMemberQueryParam,
    SbpSysAudienceTeamMemberService,
)
from .org import (
    SbpSysOrgCRUD,
    SbpSysOrgModel,
    SbpSysOrgOutSchema,
    SbpSysOrgQueryParam,
    SbpSysOrgService,
)
from .org_member import (
    SbpSysOrgMemberCRUD,
    SbpSysOrgMemberModel,
    SbpSysOrgMemberOutSchema,
    SbpSysOrgMemberQueryParam,
    SbpSysOrgMemberService,
)
from .rank import SbpSysRankModel, SbpSysRankOutSchema, SbpSysRankQueryParam
from .user import (
    SbpSysUserCRUD,
    SbpSysUserModel,
    SbpSysUserOutSchema,
    SbpSysUserQueryParam,
    SbpSysUserService,
)

__all__ = [
    "SbpSysAudienceTeamMemberCRUD",
    "SbpSysAudienceTeamMemberModel",
    "SbpSysAudienceTeamMemberOutSchema",
    "SbpSysAudienceTeamMemberQueryParam",
    "SbpSysAudienceTeamMemberService",
    "SbpSysAudienceTeamModel",
    "SbpSysAudienceTeamOutSchema",
    "SbpSysAudienceTeamQueryParam",
    "SbpSysOrgCRUD",
    "SbpSysOrgMemberCRUD",
    "SbpSysOrgMemberModel",
    "SbpSysOrgMemberOutSchema",
    "SbpSysOrgMemberQueryParam",
    "SbpSysOrgMemberService",
    "SbpSysOrgModel",
    "SbpSysOrgOutSchema",
    "SbpSysOrgQueryParam",
    "SbpSysOrgService",
    "SbpSysRankModel",
    "SbpSysRankOutSchema",
    "SbpSysRankQueryParam",
    "SbpSysUserCRUD",
    "SbpSysUserModel",
    "SbpSysUserOutSchema",
    "SbpSysUserQueryParam",
    "SbpSysUserService",
]
