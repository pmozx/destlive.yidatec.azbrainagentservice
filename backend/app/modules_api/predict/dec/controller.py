"""`/v3` AI 预测契约接口：01 `POST /v3/dec/chat` 与 02 `POST /v3/dec/events`。

控制器只做参数接收、请求头一致性校验、幂等回放、`type=2` 短路、领域编排与回执登记；
02 命中幂等回放时走自定义分支（只调 04、校验 `cycle_ref` / `config_version`、替换三键）；
对外只可能出现预测域八码（02 不出现 `SHORTCUT_UNAVAILABLE`），未预期异常统一降级为
503 `SERVICE_UNAVAILABLE`（日志只记请求编号、事件编号与异常类型，不落员工消息原文）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from app.core.logger import logger
from app.modules.predict.dec.observability import record_response_body, record_scene
from app.modules.predict.dec.schema import (
    DecConfigNotFoundError,
    DecEventIdentityConflictError,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
    JourneyState,
    TaskCard,
)
from app.modules.predict.dec.service import evaluate_chat, evaluate_event, verify_event_replay

from ...base.errors import (
    CONFIG_NOT_FOUND,
    FACTS_EXPIRED,
    IDEMPOTENCY_CONFLICT,
    INVALID_REQUEST,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
    VERSION_MISMATCH,
    ContractApiError,
)
from ...base.idempotency import GuardEntry
from .idempotency import (
    build_event_identity,
    dec_idempotent_event,
    dec_idempotent_request,
    parse_event_identity,
    record_dec_receipt,
    replay_dec_response,
)
from .route import DecRouter
from .schema import (
    DEC_EVENT_COMMON_RESPONSES,
    REQUEST_ID_HEADER,
    DecCardAction,
    DecChatRequest,
    DecChatResponse,
    DecEventRequest,
    DecEventResponse,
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
        reservation_result = entry.reservation.result
        body = reservation_result.get("body") if isinstance(reservation_result, dict) else None
        record_response_body(body)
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
        journeys=_build_journeys(result.journeys),
        answer=result.answer,
        cards=_build_cards(result.cards),
    )


@dataclass(frozen=True)
class _EventOutcome:
    """02 首次处理成功后的内部结果：响应模型与回执所需的周期引用。"""

    response: DecEventResponse
    cycle_ref: str


def _build_journeys(states: list[JourneyState]) -> list[DecJourneyState]:
    """把领域旅程状态映射成响应模型列表。

    Args:
        states: 引擎产出的领域旅程状态列表。

    Returns:
        list[DecJourneyState]: 响应体 `journeys[]` 的模型列表。
    """
    return [
        DecJourneyState(
            journey_instance_id=state.journey_instance_id,
            current_stage_ids=list(state.current_stage_ids),
            completed=state.completed,
            reason=state.reason,
        )
        for state in states
    ]


def _build_cards(cards: list[TaskCard]) -> list[DecTaskCard]:
    """把领域任务卡映射成响应模型列表。

    Args:
        cards: 引擎产出的领域卡片列表。

    Returns:
        list[DecTaskCard]: 响应体 `cards[]` 的模型列表。
    """
    return [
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
        for card in cards
    ]


@DecRouter.post(
    "/events",
    status_code=status.HTTP_200_OK,
    summary="事件决策",
    response_model=DecEventResponse,
    responses=DEC_EVENT_COMMON_RESPONSES,
)
async def dec_events(
    request: Request,
    entry: Annotated[GuardEntry | None, Depends(dec_idempotent_event)],
    payload: DecEventRequest,
) -> DecEventResponse | JSONResponse:
    """接口 02 事件决策：事件身份幂等、自定义回放、03/04 回查、确定性判定与回执登记。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 与管理幂等回执登记。
        entry: 幂等受理记录；正文/请求头不满足预约条件时为 None。
        payload: 已通过校验的请求体。

    Returns:
        DecEventResponse | JSONResponse: 首次成功响应模型，或自定义回放响应。
    """
    try:
        outcome = await _handle_dec_event(request, entry, payload)
    except ContractApiError:
        raise
    except Exception as exc:  # noqa: BLE001 未预期异常统一降级 503，日志不带请求正文
        logger.error(
            "预测事件决策未预期异常：request_id={} event_id={} error_type={}",
            payload.request_id,
            payload.event.id,
            type(exc).__name__,
        )
        raise ContractApiError(
            SERVICE_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        ) from None
    if isinstance(outcome, JSONResponse):
        return outcome
    await record_dec_receipt(
        request,
        entry,
        status_code=status.HTTP_200_OK,
        body=outcome.response,
        extra={
            "event_identity": build_event_identity(
                payload.event,
                cycle_ref=outcome.cycle_ref,
                config_version=payload.config_version,
            )
        },
    )
    return outcome.response


async def _handle_dec_event(
    request: Request,
    entry: GuardEntry | None,
    payload: DecEventRequest,
) -> _EventOutcome | JSONResponse:
    """处理 02 事件决策主体：头一致性、自定义幂等回放、业务编排与响应组装。

    Args:
        request: 当前请求，用于读取 `X-Request-Id` 请求头。
        entry: 幂等受理记录；为 None 时按参数校验失败处理。
        payload: 已通过校验的请求体。

    Returns:
        _EventOutcome | JSONResponse: 首次处理成功结果，或自定义幂等回放响应。

    Raises:
        ContractApiError: 入参裁决失败、回放冲突或领域错误翻译后的契约异常。
    """
    if request.headers.get(REQUEST_ID_HEADER) != payload.request_id:
        raise ContractApiError(INVALID_REQUEST, request_id=payload.request_id)
    if entry is None:
        raise ContractApiError(INVALID_REQUEST, request_id=payload.request_id)
    if entry.reservation.is_replay:
        return await _replay_dec_event(entry, payload)
    try:
        result = await evaluate_event(
            config_version=payload.config_version,
            facts_ref=payload.facts_ref,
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
    response = DecEventResponse(
        request_id=payload.request_id,
        config_version=payload.config_version,
        facts_ref=payload.facts_ref,
        journeys=_build_journeys(result.journeys),
        answer=result.answer,
        cards=_build_cards(result.cards),
        event_id=payload.event.id,
    )
    return _EventOutcome(response=response, cycle_ref=result.cycle_ref)


async def _replay_dec_event(entry: GuardEntry, payload: DecEventRequest) -> JSONResponse:
    """02 幂等命中回放：只回查 04 并按固定顺序比对，一致则替换三键返回首次决定。

    台账行一律不动（不释放、不回写）；回执 `event_identity` 缺失或结构非法、
    或回执响应体非法时记错误日志并返回 503，不自动重算、不作废台账。

    Args:
        entry: 本次幂等受理记录（已命中回放）。
        payload: 已通过校验的当前请求体。

    Returns:
        JSONResponse: 带 `X-Idempotent-Replay: true` 的回放响应（保留首次 `journeys/answer/cards`）。

    Raises:
        ContractApiError: 回执损坏（503）、周期或版本冲突（409）或 04 回查失败映射后的契约异常。
    """
    result_ref = entry.reservation.result or {}
    identity = parse_event_identity(result_ref)
    record_scene("HOME")
    if identity is None:
        logger.error(
            "预测 02 回放回执 event_identity 缺失或结构非法：request_id={} event_id={}",
            payload.request_id,
            payload.event.id,
        )
        raise ContractApiError(
            SERVICE_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        )
    body = result_ref.get("body")
    if not isinstance(body, dict):
        logger.error(
            "预测 02 回放回执响应体缺失或结构非法：request_id={} event_id={}",
            payload.request_id,
            payload.event.id,
        )
        raise ContractApiError(
            SERVICE_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        )
    try:
        await verify_event_replay(
            config_version=payload.config_version,
            facts_ref=payload.facts_ref,
            receipt_cycle_ref=identity["cycle_ref"],
            receipt_config_version=identity["config_version"],
        )
    except DecEventIdentityConflictError as exc:
        raise ContractApiError(IDEMPOTENCY_CONFLICT, request_id=payload.request_id) from exc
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
    replayed_body = {
        **body,
        "request_id": payload.request_id,
        "config_version": payload.config_version,
        "facts_ref": payload.facts_ref,
    }
    record_response_body(replayed_body)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=replayed_body,
        headers={"X-Idempotent-Replay": "true"},
    )
