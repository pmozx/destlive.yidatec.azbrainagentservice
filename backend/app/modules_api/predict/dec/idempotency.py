"""`/v3/dec` 幂等适配：01 按 `request_id` + 正文摘要，02 按 `event.id` + 事件身份投影。

口径（接口契约 01 / 02 / 设计 §5.7）：

1. 01：``scope='request'``、``biz_id=request_id``，摘要为**请求体规范化 JSON** 的 SHA-256
   （`canonical_json_sha256`，键序与空白不敏感）。注意它与签名原文第 3 行的
   `SHA-256(原始正文字节)` 口径不同：签名防篡改吃原始字节，幂等判语义同一吃规范化 JSON；
2. 02：``scope='event'``、``biz_id=event.id``，摘要为事件身份投影
   ``{event_id, event_type, 归一 subject_ref, 规范化 occurred_at}``，不含
   ``config_version`` / ``request_id`` / ``facts_ref``，使版本漂移能落 `VERSION_MISMATCH`；
3. 同键同摘要命中已完成记录 → 回放首次响应（带 `X-Idempotent-Replay: true`）；
   同键异摘要或原请求仍在处理中 → 409 `IDEMPOTENCY_CONFLICT`；
4. **所有失败路径释放预约且不写回执**：控制器抛错经依赖生成器的异常出口 `abandon`；
   `type=2` 短路的 503 `SHORTCUT_UNAVAILABLE` 同样释放预约、不写回执；
5. 依赖早于请求模型校验执行：只有正文能通过请求模型校验、且 `X-Request-Id`
   头与正文 `request_id` 一致时才预约，其余形状直接跳过（返回 None），不触碰幂等台账；
6. 02 首次成功回执额外保存 ``event_identity``（四元组 + ``cycle_ref`` + ``config_version``），
   回放只读台账、不回写；
7. 幂等台账（DB）不可用失败关闭为 503 `SERVICE_UNAVAILABLE`。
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
from ...base.idempotency import SCOPE_EVENT, SCOPE_REQUEST, GuardEntry, IdempotencyGuard
from .schema import (
    REQUEST_ID_HEADER,
    DecChatRequest,
    DecChatResponse,
    DecEventDetail,
    DecEventRequest,
    DecEventResponse,
    event_identity_projection,
)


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


def _extract_event_id(payload: Any) -> str | None:
    """从正文取 02 幂等键：`event.id` 去空白非空时返回原值，不退化为 `request_id`。

    Args:
        payload: 已解析的原始 JSON 正文。

    Returns:
        str | None: 可用作幂等键的 `event.id` 原值；形状不符时为 None。
    """
    if not isinstance(payload, dict):
        return None
    event = payload.get("event")
    if not isinstance(event, dict):
        return None
    value = event.get("id")
    return value if isinstance(value, str) and value.strip() else None


def _event_identity_payload(payload: Any) -> dict[str, str]:
    """02 幂等摘要输入：按请求模型口径归一后的事件身份投影（不含请求引用与版本）。

    仅在依赖已通过 `DecEventRequest` 校验后调用，因此二次校验不会失败。

    Args:
        payload: 已解析的原始 JSON 正文。

    Returns:
        dict[str, str]: 事件身份投影四元组，交由 `canonical_json_sha256` 做键序无关摘要。
    """
    model = DecEventRequest.model_validate(payload)
    return event_identity_projection(model.event)


dec_event_guard = IdempotencyGuard(
    SCOPE_EVENT,
    extract_id=_extract_event_id,
    digest_payload=_event_identity_payload,
    store_unavailable_code=SERVICE_UNAVAILABLE,
)


def build_event_identity(
    event: DecEventDetail,
    *,
    cycle_ref: str,
    config_version: str,
) -> dict[str, str]:
    """组装 02 首次成功回执里的 `event_identity` 六元组。

    Args:
        event: 已归一化的事件体。
        cycle_ref: 04 事实快照返回的入职周期引用。
        config_version: 本次请求的配置版本。

    Returns:
        dict[str, str]: 事件身份四元组 + `cycle_ref` + `config_version`。
    """
    return {
        **event_identity_projection(event),
        "cycle_ref": cycle_ref,
        "config_version": config_version,
    }


#: 02 回执 `event_identity` 必需的六个字段
_EVENT_IDENTITY_KEYS: tuple[str, ...] = (
    "event_id",
    "event_type",
    "subject_ref",
    "occurred_at",
    "cycle_ref",
    "config_version",
)


def parse_event_identity(result: dict[str, Any]) -> dict[str, str] | None:
    """从幂等回执读取并校验 `event_identity` 结构；缺失或非法返回 None。

    Args:
        result: 幂等台账回执 `result_ref`。

    Returns:
        dict[str, str] | None: 结构合法时的事件身份六元组；缺失或结构非法时为 None。
    """
    if not isinstance(result, dict):
        return None
    identity = result.get("event_identity")
    if not isinstance(identity, dict):
        return None
    parsed: dict[str, str] = {}
    for key in _EVENT_IDENTITY_KEYS:
        value = identity.get(key)
        if not isinstance(value, str):
            return None
        if key != "subject_ref" and not value:
            return None
        parsed[key] = value
    return parsed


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


def _reservable_event(request: Request, payload: Any) -> DecEventRequest | None:
    """判断 02 正文是否可作为幂等受理：模型合法且 `X-Request-Id` 头与正文 `request_id` 一致。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 请求头。
        payload: 已解析的原始 JSON 正文。

    Returns:
        DecEventRequest | None: 可预约时返回校验后的模型；形状非法或头不一致时为 None。
    """
    if not isinstance(payload, dict):
        return None
    try:
        model = DecEventRequest.model_validate(payload)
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


async def dec_idempotent_event(
    request: Request,
) -> AsyncGenerator[GuardEntry | None, None]:
    """`/v3/dec/events` 幂等依赖：按 `event.id` + 事件身份投影预约，失败释放、成功登记回执。

    正文不合 `DecEventRequest` 或 `X-Request-Id` 头与正文不一致时直接 `yield None`，
    不触碰幂等台账；命中回放时只交出受理记录，不释放也不回写台账（由控制器自定义回放）。

    Args:
        request: 当前请求，用于读取已缓存的 JSON 正文并挂接预约状态。

    Yields:
        GuardEntry | None: 本次幂等受理记录；正文/请求头不满足预约条件时为 None。
    """
    payload = await get_json_body(request)
    model = _reservable_event(request, payload)
    if model is None:
        yield None
        return

    entry = await dec_event_guard.enter(payload)
    request.state.idempotency_reservation = entry.reservation

    if entry.reservation.is_replay:
        # 回放请求不占用新预约，不能释放也不回写首次记录（台账行一律不动）
        yield entry
        return

    try:
        yield entry
    except BaseException:
        # 异常抛进生成器（断连 / 取消 / 契约错误）：用 shield 让释放动作在取消场景下仍完成
        try:
            await asyncio.shield(dec_event_guard.abandon(entry))
        except asyncio.CancelledError:
            logger.warning(
                "请求取消中，预测事件幂等预约释放转入后台执行: scope={} biz_id={}",
                SCOPE_EVENT,
                entry.biz_id,
            )
        except Exception as exc:  # noqa: BLE001 释放失败只告警，原异常继续上抛
            logger.error(
                "预测事件幂等预约异常路径释放失败（该 ID 将锁在 processing 直到 TTL 过期）: scope={} biz_id={} error_type={}",
                SCOPE_EVENT,
                entry.biz_id,
                type(exc).__name__,
            )
        raise
    else:
        if getattr(request.state, "idempotency_settled", False):
            # 控制器已提前登记回执，依赖退出只做兜底
            return
        try:
            await dec_event_guard.settle(
                entry,
                result=getattr(request.state, "idempotency_result", None),
                failed=bool(getattr(request.state, "contract_failed", False)),
                tombstone=False,
            )
        except Exception as exc:  # noqa: BLE001 收尾失败只告警，不改变已发出的响应
            logger.warning(
                "预测事件幂等收尾失败: scope={} biz_id={} error_type={}",
                SCOPE_EVENT,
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
    body: DecChatResponse | DecEventResponse,
    extra: dict[str, Any] | None = None,
) -> None:
    """登记首次回执并立即提交；回放请求或写入失败只告警，不影响已成功的响应。

    Args:
        request: 当前请求，用于把回执挂到 `request.state` 供依赖收尾判断。
        entry: 本次幂等受理记录；为 None 或回放请求时不重复登记。
        status_code: 首次响应的状态码，回放时原样发回。
        body: 已构造好的响应模型，序列化在这里做以保证回放与首次逐字段一致。
        extra: 可选的额外回执元信息（如 02 的 `event_identity`）；默认不附加。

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
            extra=extra,
        )
    except Exception as exc:  # noqa: BLE001 回执写入失败只告警，不影响已成功的业务响应
        # 不置 idempotency_settled：依赖收尾会释放预约，避免该 request_id 被锁在处理中
        logger.warning(
            "预测幂等回执登记失败（不影响已成功响应）: scope={} biz_id={} error_type={}",
            entry.reservation.scope,
            entry.biz_id,
            type(exc).__name__,
        )

