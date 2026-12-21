"""`/v3` 预测契约路由：字符串错误体、请求级 `message` 审计脱敏与失败不外泄 500 码。

与 `/v1`（`ContractApiRoute`）的差异：

1. 错误体是**两键字符串** `{"request_id"?, "error": "<CODE>"}`（取不到 `request_id` 时省略该键），
   不回 `message` / `retryable`；401 同样带 `WWW-Authenticate: HMAC realm="ai-service"`；
2. 错误码只允许预测域八码（`INVALID_REQUEST` / `INVALID_SIGNATURE` / `CONFIG_NOT_FOUND` /
   `VERSION_MISMATCH` / `IDEMPOTENCY_CONFLICT` / `FACTS_EXPIRED` / `SERVICE_UNAVAILABLE` /
   `SHORTCUT_UNAVAILABLE`）；码外异常与未预期异常统一降级为 503 `SERVICE_UNAVAILABLE`，
   **不出现 500 码**；
3. 路由类直接复用 `ApiLogRoute` 的审计包装（不经过 `ContractApiRoute` 的 `/v1` 对象错误体），
   并在进入处理链前设置请求级脱敏键 `message`（验签/校验失败也生效）。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from fastapi import Request, Response, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.request_body import peek_json_body
from app.core.router_class import ApiLogRoute, set_audit_redact_keys
from app.modules.predict.dec.observability import DecRequestObservation, observation_scope

from ...base.audit import mark_failure
from ...base.common import make_contract_router
from ...base.errors import (
    CONFIG_NOT_FOUND,
    FACTS_EXPIRED,
    IDEMPOTENCY_CONFLICT,
    INVALID_REQUEST,
    INVALID_SIGNATURE,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
    VERSION_MISMATCH,
    ContractApiError,
    ContractApiRoute,
    _from_validation_error,
)
from .schema import DEC_COMMON_RESPONSES, DecErrorResponse

#: 预测域允许出现在 `/v3` 错误体里的八个错误码
_DEC_ERROR_CODES: frozenset[str] = frozenset(
    {
        INVALID_REQUEST,
        INVALID_SIGNATURE,
        CONFIG_NOT_FOUND,
        VERSION_MISMATCH,
        IDEMPOTENCY_CONFLICT,
        FACTS_EXPIRED,
        SERVICE_UNAVAILABLE,
        SHORTCUT_UNAVAILABLE,
    }
)
#: 请求级审计脱敏键：员工消息原文只落掩码，不落审计与调试日志
_AUDIT_REDACT_KEYS: tuple[str, ...] = ("message",)


def _request_id_of(request: Request) -> str | None:
    """从已缓存的正文取 `request_id`：去空白非空才回带，取不到返回 None。

    Args:
        request: 当前请求，读取验签依赖已解析并缓存的 JSON 正文。

    Returns:
        str | None: 可回显的 `request_id` 原值；正文非对象或键值不可回显时为 None。
    """
    data = peek_json_body(request)
    value = data.get("request_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def _normalize_dec_error(exc: ContractApiError) -> ContractApiError:
    """把异常规整到预测域八码内：码外的统一降级为 503 `SERVICE_UNAVAILABLE`。

    Args:
        exc: 路由链上抛出的契约异常。

    Returns:
        ContractApiError: 码在八码内时原样返回，否则返回可重试的 503 异常。
    """
    if exc.code in _DEC_ERROR_CODES:
        return exc
    return ContractApiError(
        SERVICE_UNAVAILABLE,
        retryable=True,
        request_id=exc.request_id,
    )


def _dec_response(error: ContractApiError) -> Response:
    """构造 `/v3` 字符串错误体响应：401 带 `WWW-Authenticate`，取不到 `request_id` 时省略键。

    Args:
        error: 已规整到预测域八码内的契约异常。

    Returns:
        Response: 两键字符串错误体响应（`application/json`）。
    """
    headers: dict[str, str] = {}
    if error.status_code == status.HTTP_401_UNAUTHORIZED:
        headers["WWW-Authenticate"] = 'HMAC realm="ai-service"'
    body = DecErrorResponse(request_id=error.request_id or None, error=error.code)
    return Response(
        content=json.dumps(body.model_dump(mode="json", exclude_none=True), ensure_ascii=False),
        status_code=error.status_code,
        media_type="application/json",
        headers=headers or None,
    )


def _dec_failed(request: Request, error: ContractApiError) -> Response:
    """记录失败标记、补全 `request_id` 回显并返回字符串错误体响应。

    Args:
        request: 当前请求，用于标记失败态与从缓存正文回填 `request_id`。
        error: 已规整的契约异常。

    Returns:
        Response: 两键字符串错误体响应。
    """
    request.state.contract_failed = True
    mark_failure(request, error.code)
    if not error.request_id:
        error.request_id = _request_id_of(request)
    observation = getattr(request.state, "dec_observation", None)
    if isinstance(observation, DecRequestObservation):
        try:
            observation.finish(status_code=error.status_code, result_code=error.code)
        except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
            pass
    logger.warning("[contract /v3] {} {} | {} | {}", request.method, request.url.path, error.code, error.message)
    return _dec_response(error)


def _dec_from_status(status_code: int) -> ContractApiError:
    """把基座异常的状态码归口到预测域错误码（≥500 / 429 → 503，404 → 配置不存在，401 / 409 语义保留，其余 400）。

    Args:
        status_code: 基座 `CustomException` / `HTTPException` 携带的 HTTP 状态码。

    Returns:
        ContractApiError: 已映射状态码与契约码的预测域异常。
    """
    if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR or status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        return ContractApiError(SERVICE_UNAVAILABLE, retryable=True)
    if status_code == status.HTTP_404_NOT_FOUND:
        return ContractApiError(CONFIG_NOT_FOUND)
    if status_code == status.HTTP_401_UNAUTHORIZED:
        return ContractApiError(INVALID_SIGNATURE)
    if status_code == status.HTTP_409_CONFLICT:
        return ContractApiError(IDEMPOTENCY_CONFLICT)
    return ContractApiError(INVALID_REQUEST)


class DecContractApiRoute(ContractApiRoute):
    """`/v3` 预测契约路由类：请求级 `message` 脱敏 + 字符串错误体 + 异常不泄 500 码。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """包装审计内层处理器：先设置脱敏键，再把异常换成 `/v3` 字符串错误体。

        Returns:
            Callable[[Request], Awaitable[Response]]: 带脱敏与异常翻译的路由处理器。
        """
        # 跳过 ContractApiRoute 的 /v1 对象错误体，但直接复用 ApiLogRoute 的审计包装：
        # 异常先由审计内层落库（含被拒请求），再抛到本层转成 /v3 字符串错误体
        original_route_handler = ApiLogRoute.get_route_handler(self)

        async def custom_route_handler(request: Request) -> Response:
            set_audit_redact_keys(request, _AUDIT_REDACT_KEYS)
            observation = DecRequestObservation()
            if request.url.path.endswith("/events"):
                # 02 事件决策内部固定按 HOME 视角判定（请求正文没有 scene 字段）
                observation.record_scene("HOME")
            request.state.dec_observation = observation
            try:
                with observation_scope(observation):
                    try:
                        response = await original_route_handler(request)
                    except ContractApiError as exc:
                        return _dec_failed(request, _normalize_dec_error(exc))
                    except RequestValidationError as exc:
                        return _dec_failed(request, _from_validation_error(exc, _request_id_of(request)))
                    except CustomException as exc:
                        logger.warning(
                            "[contract /v3] {} {} 基座异常：status_code={}",
                            request.method,
                            request.url.path,
                            exc.status_code,
                        )
                        return _dec_failed(request, _dec_from_status(exc.status_code))
                    except HTTPException as exc:
                        logger.warning(
                            "[contract /v3] {} {} HTTP 异常：status_code={}",
                            request.method,
                            request.url.path,
                            exc.status_code,
                        )
                        return _dec_failed(request, _dec_from_status(exc.status_code))
                    except SQLAlchemyError as exc:
                        logger.error(
                            "[contract /v3] {} {} 数据库异常：error_type={}",
                            request.method,
                            request.url.path,
                            type(exc).__name__,
                        )
                        return _dec_failed(request, ContractApiError(SERVICE_UNAVAILABLE, retryable=True))
                    except Exception as exc:
                        logger.error(
                            "[contract /v3] {} {} 未捕获异常：error_type={}",
                            request.method,
                            request.url.path,
                            type(exc).__name__,
                        )
                        return _dec_failed(request, ContractApiError(SERVICE_UNAVAILABLE, retryable=True))
                    if observation.result_code is None:
                        observation.finish(status_code=response.status_code, result_code="OK")
                    return response
            finally:
                # 正文由验签依赖统一解析并缓存，这里只抽取允许记录的标识字段
                observation.absorb_request_body(peek_json_body(request))
                observation.log()

        return custom_route_handler


DecRouter = make_contract_router(
    prefix="/v3/dec",
    tags=["契约 /v3 AI 预测"],
    signature_unavailable_code=SERVICE_UNAVAILABLE,
    signature_unauthorized_code=INVALID_SIGNATURE,
    signature_log_body=False,
    route_class=DecContractApiRoute,
    responses=DEC_COMMON_RESPONSES,
    check_authorization=False,
)
