"""座席辅助 CTI 匹配服务：校验问题、读取可用目录快照并完成查询向量化与打分。

三条边界：

1. **不写库、不打印原文**：只读进程内目录快照，不落任何业务表；``problem`` 与目录
   文本不进日志，调用日志只含请求编号、耗时、匹配数与错误码；
2. **校验不截断**：``problem`` 去首尾空白后须为 1–2000 个 Unicode 码点，超长直接
   报校验错误，不静默截断；
3. **失败统一降级**：无可用快照、查询向量化失败、打分异常或整体超过
   ``CTI_MATCH_TIMEOUT_SECONDS`` 均抛目录不可用领域错误，由契约层翻译为 503。
"""

import asyncio
import time

from app.config.setting import settings
from app.core.clients import get_embedding_client
from app.core.logger import logger

from . import catalog
from .matcher import score_catalog
from .schema import CtiCatalogSnapshot, CtiMatchCandidate, CtiMatchResult

#: ``problem`` 去首尾空白后允许的最大 Unicode 码点数（T-16，不截断）
PROBLEM_MAX_CODE_POINTS = 2000

#: 领域错误码：契约层按异常类型翻译为 400 / 503，不直接透出内部细节
CTI_INVALID_REQUEST = "CTI_INVALID_REQUEST"
CTI_CATALOG_UNAVAILABLE = "CTI_CATALOG_UNAVAILABLE"


class CtiMatchError(Exception):
    """CTI 匹配领域错误：携带稳定错误码与中文说明，由契约层翻译为对外错误体。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CtiMatchValidationError(CtiMatchError):
    """``problem`` 校验失败：契约层映射为 400 ``INVALID_REQUEST``。"""

    def __init__(self) -> None:
        super().__init__(CTI_INVALID_REQUEST, "请检查请求编号和问题描述")


class CtiCatalogUnavailableError(CtiMatchError):
    """目录不可用：无有效快照、嵌入失败、打分异常或超时，契约层映射为 503。"""

    def __init__(self) -> None:
        super().__init__(CTI_CATALOG_UNAVAILABLE, "开单目录暂不可用")


async def match_cti_problem(*, request_id: str, problem: str) -> CtiMatchResult:
    """在可用目录快照上为座席问题计算 CTI 分类候选。

    先校验 ``problem`` 去首尾空白后的长度（1–2000 个 Unicode 码点，不截断），
    再读取可用快照；有效空目录直接返回空结果且不调用嵌入；非空目录在整体超时
    预算内完成查询向量化与余弦打分，任一失败或超时统一抛目录不可用领域错误。

    Args:
        request_id: 契约请求编号，仅用于结果回显与调用日志。
        problem: 座席输入的问题描述；首尾空白会被去除后参与校验与向量化。

    Returns:
        CtiMatchResult: 请求编号与有序候选列表；无命中时为空元组。

    Raises:
        CtiMatchValidationError: 去空白后为空或超过 2000 个 Unicode 码点。
        CtiCatalogUnavailableError: 无可用快照、嵌入失败、打分异常或整体超时。
    """
    started = time.monotonic()
    normalized_problem = problem.strip()
    if not normalized_problem or len(normalized_problem) > PROBLEM_MAX_CODE_POINTS:
        _log_failure(request_id, started, CTI_INVALID_REQUEST)
        raise CtiMatchValidationError()
    snapshot = catalog.usable_snapshot()
    if snapshot is None:
        _log_failure(request_id, started, CTI_CATALOG_UNAVAILABLE)
        raise CtiCatalogUnavailableError()
    if not snapshot.entries:
        _log_success(request_id, started, 0)
        return CtiMatchResult(request_id=request_id, matches=())
    try:
        matches = await asyncio.wait_for(
            _embed_and_score(snapshot, normalized_problem),
            timeout=float(settings.CTI_MATCH_TIMEOUT_SECONDS),
        )
    except Exception:  # noqa: BLE001 在线匹配统一失败关闭，且日志不落原始异常与原文
        _log_failure(request_id, started, CTI_CATALOG_UNAVAILABLE)
        raise CtiCatalogUnavailableError() from None
    _log_success(request_id, started, len(matches))
    return CtiMatchResult(request_id=request_id, matches=matches)


async def _embed_and_score(
    snapshot: CtiCatalogSnapshot, normalized_problem: str
) -> tuple[CtiMatchCandidate, ...]:
    """在超时预算内取得查询向量并在快照上打分。"""
    query_vector = await get_embedding_client().embed_query(normalized_problem)
    if query_vector is None:
        raise ValueError("查询向量为空")
    return score_catalog(
        snapshot,
        query_vector,
        int(settings.CTI_MATCH_SCORE_THRESHOLD),
        int(settings.CTI_MATCH_MAX_RESULTS),
    )


def _log_success(request_id: str, started: float, match_count: int) -> None:
    """记录匹配成功摘要（仅请求编号、耗时与匹配数）。"""
    elapsed_ms = (time.monotonic() - started) * 1000
    logger.info(
        "CTI 匹配完成：request_id={} elapsed_ms={:.0f} matches={}",
        request_id,
        elapsed_ms,
        match_count,
    )


def _log_failure(request_id: str, started: float, error_code: str) -> None:
    """记录匹配失败摘要（仅请求编号、耗时、匹配数与错误码）。"""
    elapsed_ms = (time.monotonic() - started) * 1000
    logger.warning(
        "CTI 匹配失败：request_id={} elapsed_ms={:.0f} matches=0 error_code={}",
        request_id,
        elapsed_ms,
        error_code,
    )
