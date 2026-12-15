"""voice 域启动引导：表结构与元数据（7 张，一表一目录，DDL 统一收敛在此）。

建表口径见 ``app.core.table_bootstrap``。旧 8 张表由手工脚本清理（``.scratch/qc-voice-redesign/
drop_legacy_voice.sql``），不进启动路径。
"""

from sqlalchemy.sql.schema import Table

from app.core.table_bootstrap import create_missing_tables

from .finding.model import VoiceFindingModel
from .qc_callback_ledger.model import VoiceQcCallbackLedgerModel
from .qc_job.model import VoiceQcJobModel
from .qc_report.model import VoiceQcReportModel
from .qc_result.model import VoiceQcResultModel
from .qc_step.model import VoiceQcStepModel
from .review.model import VoiceReviewModel

# 依赖顺序：主任务 → 步骤台账 / 判定结果 / 单通报告 / 回调台账 → 管理发现 → 复核申诉
TABLES: tuple[Table, ...] = (
    VoiceQcJobModel.__table__,
    VoiceQcStepModel.__table__,
    VoiceQcResultModel.__table__,
    VoiceQcReportModel.__table__,
    VoiceQcCallbackLedgerModel.__table__,
    VoiceFindingModel.__table__,
    VoiceReviewModel.__table__,
)


async def ensure_tables() -> list[str]:
    """幂等创建语音质检域 7 张表（已存在的表跳过，不补列、不改类型）。"""
    return await create_missing_tables(TABLES, "voice")
