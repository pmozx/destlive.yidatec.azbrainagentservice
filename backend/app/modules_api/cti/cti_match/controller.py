"""`/v1` 座席辅助 CTI 匹配接口：入站匹配（``POST /v1/tickets/cti/match``）。

对外只可能出现三码：400 ``INVALID_REQUEST``、401 ``UNAUTHORIZED``、503 ``CATALOG_UNAVAILABLE``。
控制器只做参数接收、调业务匹配服务、翻译领域错误与登记幂等回执；审计在路由类最外层设置
请求级脱敏键，``request_payload.body.problem`` 落 ``******``，``request_id`` 保留。
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request, Response, status
from fastapi.responses import JSONResponse

from app.core.logger import logger
from app.core.router_class import set_audit_redact_keys
from app.modules.cti.cti_match.service import (
    CtiCatalogUnavailableError,
    CtiMatchValidationError,
    match_cti_problem,
)

from ...base.common import make_contract_router
from ...base.errors import (
    CATALOG_UNAVAILABLE,
    INVALID_REQUEST,
    ContractApiError,
    ContractApiRoute,
)
from .idempotency import (
    CtiIdempotencyEntry,
    cti_idempotent_request,
    record_cti_receipt,
    replay_cti_response,
)
from .schema import CtiMatchItem, CtiMatchRequest, CtiMatchResponse

#: 本域请求级审计脱敏键：只影响命中该路由类的请求，不改全局敏感键表
_AUDIT_REDACT_KEYS: tuple[str, ...] = ("problem",)


class CtiContractApiRoute(ContractApiRoute):
    """CTI 契约路由类：进入验签 / 校验 / 业务处理链前先挂请求级审计脱敏键。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """包装内层路由处理器：先设置请求级脱敏键，再原样委托给契约路由类。"""
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            set_audit_redact_keys(request, _AUDIT_REDACT_KEYS)
            return await original_route_handler(request)

        return custom_route_handler


CtiRouter = make_contract_router(
    prefix="/tickets/cti",
    tags=["契约 /v1 座席辅助 CTI 匹配"],
    signature_unavailable_code=CATALOG_UNAVAILABLE,
    signature_log_body=False,
    route_class=CtiContractApiRoute,
)


@CtiRouter.post(
    "/match",
    status_code=status.HTTP_200_OK,
    summary="CTI 智能匹配",
    response_model=CtiMatchResponse,
)
async def match_cti(
    request: Request,
    entry: Annotated[CtiIdempotencyEntry | None, Depends(cti_idempotent_request)],
    payload: CtiMatchRequest,
) -> CtiMatchResponse | JSONResponse:
    """接口 01 入站匹配：命中 5 分钟回放直接回首次结果，否则匹配并立即登记幂等回执。"""
    replayed = replay_cti_response(entry)
    if replayed is not None:
        return replayed
    try:
        result = await match_cti_problem(
            request_id=payload.request_id,
            problem=payload.problem,
        )
    except CtiMatchValidationError as exc:
        raise ContractApiError(
            INVALID_REQUEST,
            exc.message,
            request_id=payload.request_id,
        ) from exc
    except CtiCatalogUnavailableError as exc:
        raise ContractApiError(
            CATALOG_UNAVAILABLE,
            exc.message,
            retryable=True,
            request_id=payload.request_id,
        ) from exc
    except Exception as exc:  # noqa: BLE001 未预期异常统一降级为目录不可用，日志不带问题原文
        # 只记请求编号与异常类型：异常消息或堆栈可能夹带 problem 原文，不能落日志
        logger.error(
            "CTI 匹配未预期异常：request_id={} error_type={}",
            payload.request_id,
            type(exc).__name__,
        )
        raise ContractApiError(
            CATALOG_UNAVAILABLE,
            retryable=True,
            request_id=payload.request_id,
        ) from None
    response = CtiMatchResponse(
        request_id=result.request_id,
        matches=[
            CtiMatchItem(info_id=item.info_id, percent=item.percent)
            for item in result.matches
        ],
    )
    if entry is not None:
        await record_cti_receipt(
            request,
            entry,
            status_code=status.HTTP_200_OK,
            body=response,
        )
    return response
