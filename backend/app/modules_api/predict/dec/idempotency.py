"""`/v3/dec/chat` 幂等适配（`scope='request'`）：同键同摘要回放、异摘要或处理中 409、失败释放。

口径（接口契约 01 / 设计 §5.7）：

1. ``biz_id=request_id``；摘要为**请求体规范化 JSON** 的 SHA-256（`canonical_json_sha256`，
   键序与空白不敏感）。注意它与签名原文第 3 行的 `SHA-256(原始正文字节)` 口径不同：
   签名防篡改吃原始字节，幂等判语义同一吃规范化 JSON，两者各自都对；
2. 同键同摘要命中已完成记录 → 直接回放首次响应（带 `X-Idempotent-Replay: true`）；
   同键异摘要或原请求仍在处理中 → 409 `IDEMPOTENCY_CONFLICT`（处理中可重试）；
3. **所有失败路径释放预约且不写回执**：控制器抛错经依赖生成器的异常出口 `abandon`；
   `type=2` 短路的 503 `SHORTCUT_UNAVAILABLE` 同样释放预约、不写回执；
4. 依赖早于请求模型校验执行：只有正文能通过 `DecChatRequest` 校验、且 `X-Request-Id`
   头与正文 `request_id` 一致时才预约，其余形状直接跳过（返回 None），不触碰幂等台账，
   让请求模型或控制器给出既有 400 校验文案；
5. 幂等台账（DB）不可用失败关闭为 503 `SERVICE_UNAVAILABLE`。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.core.logger import logger
from app.core.request_body import get_json_body

from ...base.deps import record_receipt
from ...base.errors import SERVICE_UNAVAILABLE
from ...base.idempotency import SCOPE_REQUEST, GuardEntry, IdempotencyGuard
from .schema import REQUEST_ID_HEADER, DecChatRequest, DecChatResponse


def _extract_request_id(payload: Any) -> str | None:
    """从正文取幂等键：仅当 `request_id` 是去空白非空的字符串时返回原值。

    Args:
        payload: 已解析的原始 JSON 正文。

    Returns:
        str | None: 可用作幂等键的 `request_id` 原值；形状不符时为 None。
    """
    if not isinstance(payload, dict):
        return None
    value = payload.get("request_id")
    return value if isinstance(value, str) and value.strip() else None


def _identity_payload(payload: Any) -> Any:
    """幂等摘要输入即原始请求正文（不剔除任何字段，规范化 JSON 摘要）。

    Args:
        payload: 已解析的原始 JSON 正文。

    Returns:
        Any: 原样返回的正文，交由 `canonical_json_sha256` 做键序无关摘要。
    """
    return payload


dec_guard = IdempotencyGuard(
    SCOPE_REQUEST,
    extract_id=_extract_request_id,
    digest_payload=_identity_payload,
    store_unavailable_code=SERVICE_UNAVAILABLE,
)


def _reservable_request(request: Request, payload: Any) -> DecChatRequest | None:
    """判断正文是否可作为幂等受理：模型合法且 `X-Request-Id` 头与正文 `request_id` 一致。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 请求头。
        payload: 已解析的原始 JSON 正文。

    Returns:
        DecChatRequest | None: 可预约时返回校验后的模型；形状非法或头不一致时为 None。
    """
    if not isinstance(payload, dict):
        return None
    try:
        model = DecChatRequest.model_validate(payload)
    except ValidationError:
        return None
    if request.headers.get(REQUEST_ID_HEADER) != model.request_id:
        return None
    return model


async def dec_idempotent_request(
    request: Request,
) -> AsyncGenerator[GuardEntry | None, None]:
    """`/v3/dec/chat` 幂等依赖：预约 → 交给路由 → 异常释放 / 正常收尾。

    正文不合 `DecChatRequest` 或 `X-Request-Id` 头与正文不一致时直接 `yield None`，
    不触碰幂等台账；首次受理在路由抛错（含契约失败）时经异常出口释放预约，
    成功响应由控制器提前 `record_dec_receipt` 登记回执。

    Args:
        request: 当前请求，用于读取已缓存的 JSON 正文并挂接预约状态。

    Yields:
        GuardEntry | None: 本次幂等受理记录；正文/请求头不满足预约条件时为 None。
    """
    payload = await get_json_body(request)
    model = _reservable_request(request, payload)
    if model is None:
        yield None
        return

    entry = await dec_guard.enter(payload)
    request.state.idempotency_reservation = entry.reservation

    if entry.reservation.is_replay:
        # 回放请求没有占用新预约，不能释放首次记录
        yield entry
        return

    try:
        yield entry
    except BaseException:
        # 异常抛进生成器（断连 / 取消 / 契约错误）：用 shield 让释放动作在取消场景下仍完成
        try:
            await asyncio.shield(dec_guard.abandon(entry))
        except asyncio.CancelledError:
            logger.warning(
                "请求取消中，预测幂等预约释放转入后台执行: scope={} biz_id={}",
                SCOPE_REQUEST,
                entry.biz_id,
            )
        except Exception as exc:  # noqa: BLE001 释放失败只告警，原异常继续上抛
            logger.error(
                "预测幂等预约异常路径释放失败（该 ID 将锁在 processing 直到 TTL 过期）: scope={} biz_id={} error_type={}",
                SCOPE_REQUEST,
                entry.biz_id,
                type(exc).__name__,
            )
        raise
    else:
        if getattr(request.state, "idempotency_settled", False):
            # 控制器已提前登记回执，依赖退出只做兜底
            return
        try:
            await dec_guard.settle(
                entry,
                result=getattr(request.state, "idempotency_result", None),
                failed=bool(getattr(request.state, "contract_failed", False)),
                tombstone=False,
            )
        except Exception as exc:  # noqa: BLE001 收尾失败只告警，不改变已发出的响应
            logger.warning(
                "预测幂等收尾失败: scope={} biz_id={} error_type={}",
                SCOPE_REQUEST,
                entry.biz_id,
                type(exc).__name__,
            )


def replay_dec_response(entry: GuardEntry | None) -> JSONResponse | None:
    """命中幂等回放时构造首次结果响应；其余情况返回 None。

    Args:
        entry: 本次幂等受理记录；正文/请求头不满足预约条件时为 None。

    Returns:
        JSONResponse | None: 带 `X-Idempotent-Replay: true` 的回放响应；未命中回放时为 None。
    """
    if entry is None or not entry.reservation.is_replay:
        return None
    payload = entry.reservation.result or {}
    return JSONResponse(
        status_code=int(payload.get("status_code", 200)),
        content=payload.get("body", {}),
        headers={"X-Idempotent-Replay": "true"},
    )


async def record_dec_receipt(
    request: Request,
    entry: GuardEntry | None,
    *,
    status_code: int,
    body: DecChatResponse,
) -> None:
    """登记首次回执并立即提交；回放请求或写入失败只告警，不影响已成功的响应。

    Args:
        request: 当前请求，用于把回执挂到 `request.state` 供依赖收尾判断。
        entry: 本次幂等受理记录；为 None 或回放请求时不重复登记。
        status_code: 首次响应的状态码，回放时原样发回。
        body: 已构造好的响应模型，序列化在这里做以保证回放与首次逐字段一致。

    Returns:
        None: 回执已立即提交；写入失败只记告警并交由依赖收尾释放预约。
    """
    if entry is None or entry.reservation.is_replay:
        return
    try:
        await record_receipt(
            request,
            entry.reservation,
            status_code=status_code,
            body=body,
        )
    except Exception as exc:  # noqa: BLE001 回执写入失败只告警，不影响已成功的业务响应
        # 不置 idempotency_settled：依赖收尾会释放预约，避免该 request_id 被锁在处理中
        logger.warning(
            "预测幂等回执登记失败（不影响已成功响应）: scope={} biz_id={} error_type={}",
            SCOPE_REQUEST,
            entry.biz_id,
            type(exc).__name__,
        )
