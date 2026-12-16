"""v1 路由总表：域前缀 → 该域 controller 清单（唯一路由事实来源）。

新增业务模块时：在 app/modules/<域>/<功能>/controller.py 定义 Router，
再到此表登记即可，禁止在 create_app 中散落 include_router。

对外前缀统一为 /api/v1（前端 axios baseURL、Vite 代理键与之一致）；
/docs、/openapi.json、/healthz 等应用级入口仍在根路径，不参与该前缀。
"""

from fastapi import APIRouter

from app.modules.kb.chat.controller import KbChatRouter
from app.modules.kb.chat_message.controller import KbChatMessageRouter
from app.modules.kb.chat_metric.controller import KbChatTurnMetricRouter
from app.modules.kb.chat_session.controller import KbChatSessionRouter
from app.modules.kb.document_preview.controller import KbDocumentRouter
from app.modules.kb.dup_group.controller import KbDupGroupRouter
from app.modules.kb.home_stats.controller import KbHomeStatsRouter
from app.modules.kb.publication.controller import KbPublicationRouter
from app.modules.kb.parse_job.admin_controller import KbParseJobRouter
from app.modules.kb.retrieval.controller import KbRetrievalRouter
from app.modules.system.access_trace.controller import AccessTraceRouter
from app.modules.system.agent_config.controller import SystemAgentConfigRouter
from app.modules.system.agent_runtime.controller import AgentRuntimeRouter
from app.modules.system.api_log.controller import SystemApiLogRouter
from app.modules.system.model_config.controller import SystemModelConfigRouter
from app.modules.system.prompt_template.controller import SystemPromptTemplateRouter
from app.modules.system.storage.controller import StorageRouter
from app.modules.voice.finding.controller import VoiceFindingRouter
from app.modules.voice.qc_callback_ledger.controller import VoiceQcCallbackLedgerRouter
from app.modules.voice.qc_report.controller import VoiceQcReportRouter
from app.modules.voice.review.controller import VoiceReviewRouter
from app.modules_gsi.faq.faq_publication.controller import SbpFaqPublicationRouter
from app.modules_gsi.km.doc_publication.controller import SbpKmDocPublicationRouter
from app.modules_gsi.resources import DECLARED_ROUTERS
from app.modules_gsi.sys.audience_team_member.controller import SbpSysAudienceTeamMemberRouter
from app.modules_gsi.sys.org.controller import SbpSysOrgRouter
from app.modules_gsi.sys.org_member.controller import SbpSysOrgMemberRouter
from app.modules_gsi.sys.user.controller import SbpSysUserRouter

API_PREFIX = "/api/v1"

DOMAIN_CONTROLLERS: dict[str, list[APIRouter]] = {
    "/system": [
        SystemApiLogRouter,
        AccessTraceRouter,
        StorageRouter,
        SystemModelConfigRouter,
        SystemPromptTemplateRouter,
        SystemAgentConfigRouter,
        AgentRuntimeRouter,
    ],
    "/kb": [
        KbPublicationRouter,
        KbParseJobRouter,
        KbDupGroupRouter,
        KbRetrievalRouter,
        KbChatSessionRouter,
        KbChatMessageRouter,
        KbChatTurnMetricRouter,
        KbChatRouter,
        KbDocumentRouter,
        KbHomeStatsRouter,
    ],
    "/voice": [
        VoiceQcReportRouter,
        VoiceQcCallbackLedgerRouter,
        VoiceFindingRouter,
        VoiceReviewRouter,
    ],
    "/gsi": [
        # 加工资源：有自己的 CRUD 方法（联表 / 反查 / 建树 / 规则解析），路由手写
        SbpSysOrgRouter,
        SbpSysOrgMemberRouter,
        SbpSysAudienceTeamMemberRouter,
        SbpSysUserRouter,
        SbpKmDocPublicationRouter,
        SbpFaqPublicationRouter,
        # 原表直出：由 app/modules_gsi/resources.py 的声明表生成
        *DECLARED_ROUTERS,
    ],
}


def _build_router(prefix: str, controllers: list[APIRouter]) -> APIRouter:
    """把同一域下的多个 controller 挂到同一个域前缀下。"""
    router = APIRouter(prefix=prefix)
    for controller in controllers:
        router.include_router(controller)
    return router


api_v1 = APIRouter(prefix=API_PREFIX)
for _prefix, _controllers in DOMAIN_CONTROLLERS.items():
    api_v1.include_router(_build_router(_prefix, _controllers))
