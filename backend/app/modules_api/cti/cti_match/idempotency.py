"""`/v1/tickets/cti/match` 幂等适配（``scope='request'``）：5 分钟回放窗口、冲突 400 与 90 天保留期。

口径（设计 §2.2 / spec）：

1. ``biz_id=request_id``；正文摘要为 ``{request_id, problem}`` 的规范化 JSON SHA-256
   （``problem`` 原文参与，不 strip、不截断，键序与空白不敏感）；
2. 首次成功立即登记回执 ``{status_code, body, first_success_at}``（13 位毫秒），
   首次失败（400 / 401 / 503）释放预约；回执保留期取 ``CTI_IDEMPOTENCY_RETENTION_DAYS``；
3. 同编号同正文距 ``first_success_at`` ≤ 5 分钟回放首次成功 body（带
   ``X-Idempotent-Replay: true``，不重写回执）；超窗但记录未清理时按当前快照重算并覆盖回执、
   刷新 ``first_success_at``（保留期重新计时，并发重算后写胜出）；
4. 同编号不同正文（记录未清理时，无论是否超窗）与同编号仍在处理中均返回
   400 ``INVALID_REQUEST``（``retryable=false``）；
5. 台账 DB 不可用失败关闭为 503 ``CATALOG_UNAVAILABLE``；记录被清理后同编号按新请求处理；
6. 依赖早于请求模型校验执行：只有正文形状与 ``CtiMatchRequest`` 的合法两字段形态一致时才预约，
   其余形状直接跳过，让请求模型落既有 400 校验文案。
"""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.config.setting import settings
from app.core.logger import logger
from app.core.request_body import get_json_body
from app.core.security_signature import now_ms
from app.utils.common_util import canonical_json_sha256

from ...base.errors import (
    CATALOG_UNAVAILABLE,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    ContractApiError,
)
from ...base.idempotency import SCOPE_REQUEST, Reservation, complete, release, reserve
from .schema import REQUEST_ID_MAX_LENGTH, CtiMatchResponse

#: 本次动作：首次受理（成功后写回执、失败释放）
ACTION_NEW = "new"
#: 本次动作：窗口内命中首次成功回执，直接回放
ACTION_REPLAY = "replay"
#: 本次动作：超窗但记录未清理，按当前快照重算并覆盖回执
ACTION_RECOMPUTE = "recompute"

#: 同编号异正文冲突文案（中文、不提及内部状态；retryable=false）
CONFLICT_MESSAGE = "请求编号已用于不同的请求正文，请使用新的请求编号。"
#: 同编号仍在处理中文案（固定文案，与设计文档 / 票面一致）
PROCESSING_MESSAGE = "请求编号正在处理中，请使用新的请求编号"


@dataclass(frozen=True)
class CtiIdempotencyEntry:
    """一次 CTI 请求的幂等受理结果：新建 / 回放 / 超窗重算。"""

    request_id: str
    body_hash: str
    action: str
    result: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        """本次请求是否命中 5 分钟窗口内的首次成功回执。"""
        return self.action == ACTION_REPLAY


def _extract_digest_payload(payload: Any) -> dict[str, str] | None:
    """从原始 JSON 正文提取幂等摘要输入；形状或类型不合请求模型时返回 None。

    依赖早于 Pydantic 模型校验执行：只有正文是键集恰为 ``request_id`` / ``problem``
    的 JSON 对象，且两值均为 str、``request_id`` 去空白非空且长度不超过 128 时才预约；
    其余形状交由请求模型给出既有 400 校验文案，不触碰幂等台账。

    Args:
        payload: 已解析的原始 JSON 正文。

    Returns:
        dict[str, str] | None: 摘要输入 ``{request_id, problem}``；不合形状时为 None。
    """
    if not isinstance(payload, dict) or set(payload) != {"request_id", "problem"}:
        return None
    request_id = payload.get("request_id")
    problem = payload.get("problem")
    if not isinstance(request_id, str) or not isinstance(problem, str):
        return None
    if not request_id.strip() or len(request_id) > REQUEST_ID_MAX_LENGTH:
        return None
    return {"request_id": request_id, "problem": problem}


async def _reserve_cti(request_id: str, body_hash: str) -> Reservation:
    """预约 CTI 幂等键并翻译契约错误（台账不可用 → 503，冲突/处理中 → 400 回显 request_id）。

    Args:
        request_id: 幂等键（契约 ``request_id``）。
        body_hash: ``{request_id, problem}`` 规范化 JSON 的 SHA-256 摘要。

    Returns:
        Reservation: 预约结果；冲突、处理中或台账不可用抛 ``ContractApiError``。
    """
    try:
        return await reserve(
            scope=SCOPE_REQUEST,
            biz_id=request_id,
            body_hash=body_hash,
            ttl_days=int(settings.CTI_IDEMPOTENCY_RETENTION_DAYS),
            conflict_code=INVALID_REQUEST,
            conflict_message=CONFLICT_MESSAGE,
            processing_message=PROCESSING_MESSAGE,
        )
    except ContractApiError as exc:
        if exc.code == INTERNAL_ERROR:
            raise ContractApiError(
                CATALOG_UNAVAILABLE,
                retryable=True,
                request_id=request_id,
            ) from exc
        raise ContractApiError(
            exc.code,
            exc.message,
            retryable=exc.retryable,
            request_id=request_id,
        ) from exc


def _classify(
    reservation: Reservation,
    request_id: str,
    body_hash: str,
) -> CtiIdempotencyEntry:
    """把预约结果分成三类动作：首次受理 / 窗口内回放 / 超窗重算。

    Args:
        reservation: 契约基座返回的预约结果（``new`` 或带首次回执的 ``replay``）。
        request_id: 幂等键。
        body_hash: 正文摘要。

    Returns:
        CtiIdempotencyEntry: 归类后的动作与（回放时的）首次回执。
    """
    if not reservation.is_replay:
        return CtiIdempotencyEntry(
            request_id=request_id,
            body_hash=body_hash,
            action=ACTION_NEW,
        )
    result = reservation.result if isinstance(reservation.result, dict) else None
    first_success_at = result.get("first_success_at") if result is not None else None
    window_ms = int(settings.CTI_MATCH_IDEMPOTENCY_WINDOW_SECONDS) * 1000
    if (
        isinstance(first_success_at, int)
        and not isinstance(first_success_at, bool)
        and now_ms() - first_success_at <= window_ms
    ):
        return CtiIdempotencyEntry(
            request_id=request_id,
            body_hash=body_hash,
            action=ACTION_REPLAY,
            result=result,
        )
    return CtiIdempotencyEntry(
        request_id=request_id,
        body_hash=body_hash,
        action=ACTION_RECOMPUTE,
    )


async def _release_quietly(request_id: str, body_hash: str) -> None:
    """失败路径释放预约：释放失败只告警，不改变已发出的响应。

    Args:
        request_id: 幂等键。
        body_hash: 正文摘要。
    """
    try:
        await release(scope=SCOPE_REQUEST, biz_id=request_id, body_hash=body_hash)
    except Exception as exc:  # noqa: BLE001 释放失败只告警，避免掩盖已发出的响应
        logger.warning(
            "CTI 幂等预约释放失败: request_id={} error_type={}",
            request_id,
            type(exc).__name__,
        )


async def cti_idempotent_request(
    request: Request,
) -> AsyncGenerator[CtiIdempotencyEntry | None, None]:
    """CTI 幂等依赖：预约 → 交给路由 → 首次失败释放；回放与超窗重算不释放历史记录。

    依赖早于请求模型校验执行：正文形状不合 ``CtiMatchRequest`` 时直接跳过（返回 None），
    让请求模型照常落既有 400 校验文案。首次受理（``new``）在路由异常或契约失败时释放
    预约；回放（``replay``）与超窗重算（``recompute``）不释放历史回执，超窗重算成功后
    由控制器覆盖回执。

    Args:
        request: 当前请求，用于读取已缓存的 JSON 正文并挂接预约状态。

    Yields:
        CtiIdempotencyEntry | None: 受理结果；正文形状不合请求模型时为 None。
    """
    digest_inputs = _extract_digest_payload(await get_json_body(request))
    if digest_inputs is None:
        yield None
        return

    request_id = digest_inputs["request_id"]
    body_hash = canonical_json_sha256(digest_inputs)
    reservation = await _reserve_cti(request_id, body_hash)
    entry = _classify(reservation, request_id, body_hash)

    if entry.action != ACTION_NEW:
        yield entry
        return

    request.state.idempotency_reservation = reservation
    try:
        yield entry
    except BaseException:
        # 异常抛进生成器（断连 / 取消 / 路由类未接住的异常）：用 shield 让释放动作在取消场景下仍完成
        try:
            await asyncio.shield(
                release(scope=SCOPE_REQUEST, biz_id=request_id, body_hash=body_hash)
            )
        except asyncio.CancelledError:
            logger.warning(
                "请求取消中，CTI 幂等预约释放转入后台执行: request_id={}",
                request_id,
            )
        except Exception as exc:  # noqa: BLE001 释放失败只告警，原异常继续上抛
            logger.warning(
                "CTI 幂等预约异常路径释放失败: request_id={} error_type={}",
                request_id,
                type(exc).__name__,
            )
        raise
    else:
        if getattr(request.state, "idempotency_settled", False):
            # 控制器已提前登记回执，依赖退出只做兜底
            return
        await _release_quietly(request_id, body_hash)


async def record_cti_receipt(
    request: Request,
    entry: CtiIdempotencyEntry,
    *,
    status_code: int,
    body: CtiMatchResponse,
) -> None:
    """登记 CTI 幂等回执并立即提交；写入失败只告警，不影响已成功的 200 响应。

    ``result_ref`` 形状为 ``{status_code, body, first_success_at}``，其中
    ``first_success_at`` 为首次成功响应时刻的 13 位毫秒时间戳；保留期取
    ``CTI_IDEMPOTENCY_RETENTION_DAYS``。

    Args:
        request: 当前请求，用于把回执挂到 ``request.state`` 供依赖收尾判断。
        entry: 本次幂等受理结果（首次受理或超窗重算）。
        status_code: 首次响应的状态码，回放时原样发回。
        body: 已构造好的响应模型。
    """
    result = {
        "status_code": int(status_code),
        "body": body.model_dump(mode="json"),
        "first_success_at": now_ms(),
    }
    try:
        await complete(
            scope=SCOPE_REQUEST,
            biz_id=entry.request_id,
            body_hash=entry.body_hash,
            result=result,
            ttl_days=int(settings.CTI_IDEMPOTENCY_RETENTION_DAYS),
        )
    except Exception as exc:  # noqa: BLE001 回执写入失败只告警，不影响已成功的业务响应
        # 不置 idempotency_settled：依赖收尾会释放预约，避免该编号被锁在处理中
        logger.warning(
            "CTI 幂等回执登记失败（不影响已成功响应）: request_id={} error_type={}",
            entry.request_id,
            type(exc).__name__,
        )
        return
    request.state.idempotency_result = result
    request.state.idempotency_settled = True


def replay_cti_response(entry: CtiIdempotencyEntry | None) -> JSONResponse | None:
    """命中 5 分钟窗口内首次成功回执时构造回放响应；其余情况返回 None。

    Args:
        entry: 本次幂等受理结果；形状不合请求模型时可能为 None。

    Returns:
        JSONResponse | None: 带 ``X-Idempotent-Replay: true`` 的回放响应；未命中回放时为 None。
    """
    if entry is None or not entry.is_replay:
        return None
    payload = entry.result or {}
    return JSONResponse(
        status_code=int(payload.get("status_code", 200)),
        content=payload.get("body", {}),
        headers={"X-Idempotent-Replay": "true"},
    )
