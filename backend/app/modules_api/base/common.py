"""契约路由公共出口：统一路由类 / 公共依赖 / 响应声明。

每个 controller 都用 :func:`make_contract_router` 构造 Router，保证 `/v1` 路由在
「审计（`ContractApiRoute`）+ 验签 + 授权时效 + 错误体声明」上完全一致；
新增接口只需在对应 controller 里加装饰器，公共口径不复制。

P6 起契约路由均已接入业务实现（当前 28 条：kb 22 + 语音质检 3 + 座席辅助 CTI 匹配 1 + AI 预测 v3 接口 01/02 2），
骨架期的 501 出口（``skeleton``）已移除；下面 501 的响应声明保留，仅用于让调用方按同一套错误体处理预留状态。
"""

from typing import Any

from fastapi import APIRouter, Depends

from .deps import enforced_authorization, make_verified_signature, verified_signature
from .errors import ContractApiRoute, ContractErrorResponse

# 每个 /v1 操作都会出现的响应。写进 responses 才能在 Swagger 上看到错误体：
# 本组路由的错误体是裸 `{"error": {...}}`，不展示就只剩状态码，联调时无从对字段。
COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ContractErrorResponse, "description": "参数校验失败（`INVALID_REQUEST` / `SCOPE_REQUIRED`）"},
    401: {
        "model": ContractErrorResponse,
        "description": "签名缺失 / 不符 / 时间戳越窗 / nonce 重放 / 授权块过期（`UNAUTHORIZED`），带 `WWW-Authenticate`",
    },
    403: {"model": ContractErrorResponse, "description": "无访问权限或治理范围失效（`CONTEXT_OUT_OF_SCOPE`）"},
    404: {"model": ContractErrorResponse, "description": "资源不存在（`NOT_FOUND`）"},
    409: {
        "model": ContractErrorResponse,
        "description": "幂等正文不一致 / 旧修订 / 来源变化 / 结果过期（`IDEMPOTENCY_CONFLICT` / `STALE_REVISION`）",
    },
    413: {"model": ContractErrorResponse, "description": "正文或资源清单超过容量（`PAYLOAD_TOO_LARGE`）"},
    # FastAPI 有请求体/路径参数时默认会记一笔 422。本组路由已把参数校验归一成 400，
    # 这里占位改写描述，避免联调方按 422 写错误分支。
    422: {
        "model": ContractErrorResponse,
        "description": "本组**不会返回 422**：参数校验失败已归一为 400 `INVALID_REQUEST`（本条仅用于抑制默认说明）",
    },
    429: {"model": ContractErrorResponse, "description": "触发限流（`RATE_LIMITED`，`retryable=true`，带 `Retry-After`）"},
    501: {
        "model": ContractErrorResponse,
        "description": "预留状态：错误体与其它状态码同构，当前契约路由均已实现，不再返回",
    },
    503: {
        "model": ContractErrorResponse,
        "description": "依赖不可用，如权限数据 / 防重放台账 / 开单目录（`AUTHORIZATION_UNAVAILABLE` / `CATALOG_UNAVAILABLE`）",
    },
}


def make_contract_router(
    *,
    prefix: str,
    tags: list[str],
    signature_unavailable_code: str | None = None,
    signature_unavailable_message: str | None = None,
    signature_unauthorized_code: str | None = None,
    signature_log_body: bool = True,
    route_class: type[ContractApiRoute] = ContractApiRoute,
    responses: dict[int | str, dict[str, Any]] = COMMON_RESPONSES,
    check_authorization: bool = True,
) -> APIRouter:
    """构造契约 Router：路由类、验签依赖与错误响应声明一次配齐。

    Args:
        prefix: 路由前缀（拼在 `/v1` 之后）。
        tags: OpenAPI 标签列表。
        signature_unavailable_code: 验签不可用（缺密钥 / 防重放台账不可用）时落的契约码；不传沿用默认 `AUTHORIZATION_UNAVAILABLE`。
        signature_unavailable_message: 与 `signature_unavailable_code` 配套的文案；不传时内置码取默认话术。
        signature_unauthorized_code: 验签失败或 nonce 重放时落的契约码；不传沿用默认 `UNAUTHORIZED`。
        signature_log_body: 验签失败时 DEBUG 是否打印请求体原文；默认 True（既有行为），CTI 传 False。
        route_class: 路由类；默认 `ContractApiRoute`（既有行为），需在请求进入处理链前做请求级特殊处理时传子类。
        responses: OpenAPI 错误响应声明；默认 `COMMON_RESPONSES`（既有行为），预测契约传字符串错误体声明。
        check_authorization: 是否挂载正文 `authorization` 时效校验依赖；默认 True（既有 `/v1` 行为），`/v3` 预测契约无授权块且多余字段一律 400，传 False。

    Returns:
        APIRouter: 已装配契约路由类、验签/授权依赖与公共错误声明的 Router。
    """
    signature_dependency = verified_signature
    if (
        signature_unavailable_code is not None
        or signature_unavailable_message is not None
        or signature_unauthorized_code is not None
        or not signature_log_body
    ):
        signature_dependency = make_verified_signature(
            unavailable_code=signature_unavailable_code,
            unavailable_message=signature_unavailable_message,
            unauthorized_code=signature_unauthorized_code,
            log_body_on_failure=signature_log_body,
        )
    return APIRouter(
        prefix=prefix,
        tags=tags,
        route_class=route_class,
        dependencies=(
            [Depends(signature_dependency), Depends(enforced_authorization)]
            if check_authorization
            else [Depends(signature_dependency)]
        ),
        responses=responses,
    )
