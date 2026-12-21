"""`/v3` AI 预测 01 对话决策接口：`POST /v3/dec/chat`。

控制器只做参数接收、请求头一致性校验、幂等回放、`type=2` 短路、领域编排与回执登记；
对外只可能出现预测域八码，未预期异常统一降级为 503 `SERVICE_UNAVAILABLE`（日志只记
`request_id` 与异常类型，不落员工消息原文）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from app.core.logger import logger
from app.modules.predict.dec.schema import (
    DecConfigNotFoundError,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
)
from app.modules.predict.dec.service import evaluate_chat

from ...base.errors import (
    CONFIG_NOT_FOUND,
    FACTS_EXPIRED,
    INVALID_REQUEST,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
    VERSION_MISMATCH,
    ContractApiError,
)
from ...base.idempotency import GuardEntry
from .idempotency import (
    dec_idempotent_request,
    record_dec_receipt,
    replay_dec_response,
)
from .route import DecRouter
from .schema import (
    REQUEST_ID_HEADER,
    DecCardAction,
    DecChatRequest,
    DecChatResponse,
    DecJourneyState,
    DecTaskCard,
)


@DecRouter.post(
    "/chat",
    status_code=status.HTTP_200_OK,
    summary="对话决策",
    response_model=DecChatResponse,
)
async def dec_chat(
    request: Request,
    entry: Annotated[GuardEntry | None, Depends(dec_idempotent_request)],
    payload: DecChatRequest,
) -> DecChatResponse | JSONResponse:
    """接口 01 对话决策：幂等回放、入参裁决、03/04 并行回查、确定性判定与回执登记。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 与管理幂等回执登记。
        entry: 幂等受理记录；正文/请求头不满足预约条件时为 None。
        payload: 已通过校验的请求体。

    Returns:
        DecChatResponse | JSONResponse: 首次成功响应模型，或幂等回放响应。
    """
    try:
        result = await _handle_dec_chat(request, entry, payload)
    except ContractApiError:
        raise
    except Exception as exc:  # noqa: BLE001 未预期异常统一降级 503，日志不带消息原文
        logger.error(
            "预测对话决策未预期异常：request_id={} error_type={}",
            payload.request_id,
            type(exc).__name__,
        )
        raise ContractApiError(
            SERVICE_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        ) from None
    if isinstance(result, JSONResponse):
        return result
    await record_dec_receipt(
        request,
        entry,
        status_code=status.HTTP_200_OK,
        body=result,
    )
    return result


async def _handle_dec_chat(
    request: Request,
    entry: GuardEntry | None,
    payload: DecChatRequest,
) -> DecChatResponse | JSONResponse:
    """处理 01 对话决策主体：头一致性、幂等回放、`type=2` 短路、业务编排与响应组装。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 请求头。
        entry: 幂等受理记录；为 None 时按参数校验失败处理。
        payload: 已通过校验的请求体。

    Returns:
        DecChatResponse | JSONResponse: 首次成功响应模型，或幂等回放响应。

    Raises:
        ContractApiError: 入参裁决失败、外部机器人未开通或领域错误翻译后的契约异常。
    """
    if request.headers.get(REQUEST_ID_HEADER) != payload.request_id:
        raise ContractApiError(INVALID_REQUEST, request_id=payload.request_id)
    if entry is None:
        raise ContractApiError(INVALID_REQUEST, request_id=payload.request_id)

    replayed = replay_dec_response(entry)
    if replayed is not None:
        return replayed

    if payload.type == 1 and payload.shortcut_id is not None:
        logger.warning("预测 01 type=1 携带 shortcut_id，已忽略：request_id={}", payload.request_id)
    if payload.scene == "HOME" and payload.selected_task_ref is not None:
        logger.warning("预测 01 HOME 携带 selected_task_ref，已忽略：request_id={}", payload.request_id)

    if payload.type == 2:
        # 票 02 外部机器人未开通：预约已建立，抛出后由依赖异常出口释放预约、不写回执
        raise ContractApiError(SHORTCUT_UNAVAILABLE, request_id=payload.request_id)

    try:
        result = await evaluate_chat(
            config_version=payload.config_version,
            facts_ref=payload.facts_ref,
            scene=payload.scene,
            message=payload.message,
            selected_task_ref=payload.selected_task_ref if payload.scene == "CHAT" else None,
        )
    except DecConfigNotFoundError as exc:
        raise ContractApiError(CONFIG_NOT_FOUND, request_id=payload.request_id) from exc
    except DecVersionMismatchError as exc:
        raise ContractApiError(VERSION_MISMATCH, request_id=payload.request_id) from exc
    except DecFactsExpiredError as exc:
        raise ContractApiError(FACTS_EXPIRED, request_id=payload.request_id) from exc
    except DecServiceUnavailableError as exc:
        raise ContractApiError(
            SERVICE_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        ) from exc

    return DecChatResponse(
        request_id=payload.request_id,
        config_version=payload.config_version,
        facts_ref=payload.facts_ref,
        journeys=[
            DecJourneyState(
                journey_instance_id=state.journey_instance_id,
                current_stage_ids=list(state.current_stage_ids),
                completed=state.completed,
                reason=state.reason,
            )
            for state in result.journeys
        ],
        answer=result.answer,
        cards=[
            DecTaskCard(
                type="TASK",
                journey_instance_id=card.journey_instance_id,
                stage_id=card.stage_id,
                node_id=card.node_id,
                task_ref=card.task_ref,
                title=card.title,
                description=card.description,
                reason=card.reason,
                matched_rule_ids=list(card.matched_rule_ids),
                actions=[
                    DecCardAction(code=action.code, label=action.label)
                    for action in card.actions
                ],
            )
            for card in result.cards
        ],
    )
