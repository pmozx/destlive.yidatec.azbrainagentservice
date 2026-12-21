"""GSI 契约出站收口（ADR-0013 / ADR-0017）：语音质检回调/规则目录、CTI 目录与预测 03/04 回查只有这一个实现。

三条硬边界：

1. **不写库**：回调台账（``qc_callback_ledger``）由调用方在模块外维护，本模块只发请求；
2. **不自动重试**：单次失败即抛 :class:`GsiContractError`（带 ``retryable`` 标记），
   是否重试、何时补偿由流水线与后续票决定；
3. **不缓存全局 AsyncClient**：客户端按需建立或由调用方注入，单测通过
   ``httpx.AsyncClient(transport=httpx.MockTransport(...))`` 断开真实网络。

签名与入站同源：同用 :func:`build_signed_headers`；请求正文先序列化成同一份字节，
签名摘要与发送实体不会出现「两次序列化不一样」。签名路径支持按网关重写口径替换前缀
（如 UAT 外部 `/gsi-test-api/` 经 Nginx 重写为 `/gsi-api/`，签名第 6 行取重写后路径）。
预测 03/04（``dec-configs/v3/{version}`` / ``dec-facts/v3/{facts_ref}``）复用同一签名与重写口径，
并支持调用级 ``timeout``（不传沿用 ``GSI_CONTRACT_TIMEOUT``，不改变既有函数默认行为）。
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.config.setting import settings
from app.core.clients.base import trust_env_for_url
from app.core.logger import logger
from app.core.security_signature import build_signed_headers

#: GSI 契约出站路径（v3 口径：语音质检回调/规则目录；CTI 目录按接口 02 v2.2 契约）
QC_RULES_PATH = "/internal/ai/qc-rules"
QC_CALLBACK_PATH = "/internal/ai/qc-callback"
CTI_CATALOG_PATH = "/internal/ai/cti-catalog"
#: 预测 03 配置快照 / 04 事实快照路径前缀（后接版本或事实引用，均做路径段校验与转义）
DEC_CONFIGS_PATH_PREFIX = "/internal/ai/dec-configs/v3/"
DEC_FACTS_PATH_PREFIX = "/internal/ai/dec-facts/v3/"

#: 预测路径段允许格式：配置版本为 64 位小写十六进制，事实引用为 UUID（防路径穿越）
_DEC_VERSION_RE = re.compile(r"^[a-f0-9]{64}$")
_DEC_FACTS_REF_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

#: 出站成功业务码：HTTP 2xx 且 JSON 对象外层 code 命中其一才算成功
BUSINESS_SUCCESS_CODES: tuple[int, ...] = (200, 0)


@dataclass(frozen=True, slots=True)
class GsiContractResponse:
    """一次出站调用的结果投影：状态码、解析后的 JSON 对象与业务码。"""

    status_code: int
    body: dict[str, Any] | None
    text: str
    business_code: int | None = None


class GsiContractError(Exception):
    """出站契约调用失败：``code`` 是稳定分类，``retryable`` 供调用方决定是否补偿。

    ``business_code`` 是 JSON 外层业务码（非 JSON 或缺失时为 ``None``），``summary`` 是
    从 JSON 的 message/msg 或响应原文截出的文案摘要（台账 ``error_message`` 取用前脱敏）。
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        response_text: str = "",
        business_code: int | None = None,
        summary: str = "",
        response_body: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        self.response_text = response_text
        self.business_code = business_code
        self.summary = summary
        self.response_body = response_body


def build_http_client(url: str, timeout: float | None = None) -> httpx.AsyncClient:
    """按目标地址构造出站客户端（S2 注入缝：单测替换本函数以挂载假传输层）。

    Args:
        url: 目标地址，决定是否读取系统代理环境变量（内网与回环直连）。
        timeout: 调用级出站超时（秒）；不传沿用 ``GSI_CONTRACT_TIMEOUT``。
    """
    return httpx.AsyncClient(
        timeout=settings.GSI_CONTRACT_TIMEOUT if timeout is None else timeout,
        trust_env=trust_env_for_url(url),
    )


def _require_secret() -> str:
    """读取出站共享密钥；未配置时明确失败，不静默降级。"""
    secret = settings.GSI_CONTRACT_SHARED_SECRET.strip()
    if not secret:
        raise GsiContractError(
            "GSI_CONTRACT_NOT_CONFIGURED",
            "GSI 契约出站未配置共享密钥：请在 env 中设置 GSI_CONTRACT_SHARED_SECRET。",
        )
    return secret


def _base_url() -> str:
    """读取 GSI 契约服务地址；未配置时明确失败。"""
    base_url = settings.GSI_CONTRACT_BASE_URL.strip().rstrip("/")
    if not base_url:
        raise GsiContractError(
            "GSI_CONTRACT_NOT_CONFIGURED",
            "GSI 契约出站未配置服务地址：请在 env 中设置 GSI_CONTRACT_BASE_URL。",
        )
    return base_url


def _signing_path(path: str) -> str:
    """签名原文第 6 行路径：按网关重写口径替换前缀，未配置时原样返回。

    Args:
        path: 实际请求路径（``urlsplit(url).path``，含外部网关前缀）。

    Returns:
        str: 用于签名的路径（命中配置前缀时换成重写后前缀，其余原样）。
    """
    source = settings.GSI_CONTRACT_SIGN_PATH_REWRITE_FROM.strip().rstrip("/")
    target = settings.GSI_CONTRACT_SIGN_PATH_REWRITE_TO.strip().rstrip("/")
    if not source or not target:
        return path
    if path == source:
        return target or "/"
    prefix = f"{source}/"
    if path.startswith(prefix):
        return f"{target}{path[len(source):]}"
    return path


def _business_code_of(body: dict[str, Any] | None) -> int | None:
    """取 JSON 对象外层的整型业务码；缺失或类型不对返回 None。"""
    if not isinstance(body, dict):
        return None
    code = body.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    return code


def _text_summary(body: dict[str, Any] | None, text: str, limit: int = 200) -> str:
    """失败文案摘要：优先 JSON 的 message/msg，否则截断响应原文。

    Args:
        body: 已解析的 JSON 对象；非对象时为 None。
        text: 响应原文。
        limit: 摘要最大字符数。

    Returns:
        str: 单行文案摘要。
    """
    if isinstance(body, dict):
        for key in ("message", "msg"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:limit]
    return (text or "").strip()[:limit]


def _retryable_business_code(code: int | None) -> bool:
    """业务码可重试口径：429 或 5xx。

    Args:
        code: JSON 外层业务码；None 表示缺失。

    Returns:
        bool: 是否可重试。
    """
    return code is not None and (code == 429 or code >= 500)


def _dec_segment(value: str, *, pattern: re.Pattern[str], prefix: str, field: str) -> str:
    """校验并转义 03/04 路径段，拒绝不符合约定格式的输入（防路径穿越）。

    Args:
        value: 待拼入路径的原始值（配置版本或事实引用）。
        pattern: 允许格式的完整匹配正则。
        prefix: 路径前缀，仅用于错误文案定位。
        field: 字段名，仅用于错误文案定位。

    Returns:
        str: 可安全拼入 URL 路径的转义段。

    Raises:
        GsiContractError: 值不符合约定格式时拒绝拼接，不发起出站。
    """
    if not pattern.fullmatch(value):
        raise GsiContractError(
            "GSI_REQUEST_INVALID",
            f"GSI 契约出站路径段 {field} 格式非法，拒绝拼接：{prefix}",
        )
    return quote(value, safe="")


async def _send(
    method: str,
    url: str,
    body: bytes,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float | None = None,
) -> GsiContractResponse:
    """签名并发送一次出站请求；失败统一翻译成 :class:`GsiContractError`，不重试。

    成功判定为 HTTP 2xx + JSON 对象 + 外层 ``code ∈ {200, 0}``；业务码 429/5xx 或 HTTP
    429/5xx 可重试，非 JSON 的 2xx 按可重试失败，其余业务码不可重试。

    Args:
        method: HTTP 方法（GET / POST）。
        url: 目标地址。
        body: 已序列化的请求正文字节。
        client: 可注入的异步客户端；为空时按地址临时建一个并在返回前关闭。
        timeout: 调用级出站超时（秒）；不传沿用 ``GSI_CONTRACT_TIMEOUT``，不改默认行为。

    Returns:
        GsiContractResponse: 成功响应投影（含业务码）。

    Raises:
        GsiContractError: HTTP 非 2xx、非 JSON、业务码非成功或网络/超时失败。
    """
    secret = _require_secret()
    parts = urlsplit(url)
    headers = build_signed_headers(
        secret,
        client_id=settings.GSI_CONTRACT_CLIENT_ID,
        method=method,
        path=_signing_path(parts.path or "/"),
        query=parts.query or "",
        body=body,
    )
    headers["Content-Type"] = "application/json"

    owns_client = client is None
    # 工厂保持单参调用，兼容既有测试把 build_http_client 桩成 lambda url 的约定；
    # 调用级超时在请求级覆盖，对本函数临时客户端与建客户端时设超时等价。
    http_client = client if client is not None else build_http_client(url)
    request_kwargs: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
    try:
        response = await http_client.request(method, url, content=body, headers=headers, **request_kwargs)
    except httpx.TimeoutException as exc:
        raise GsiContractError(
            "GSI_TIMEOUT",
            f"GSI 契约调用超时：{url}（{type(exc).__name__}）",
            retryable=True,
        ) from exc
    except httpx.HTTPError as exc:
        raise GsiContractError(
            "GSI_NETWORK_ERROR",
            f"GSI 契约网络错误：{url}（{type(exc).__name__}: {exc}）",
            retryable=True,
        ) from exc
    finally:
        if owns_client:
            await http_client.aclose()

    text = response.text
    parsed: dict[str, Any] | None = None
    if text:
        try:
            raw = response.json()
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            parsed = raw

    business_code = _business_code_of(parsed)
    summary = _text_summary(parsed, text)
    if response.status_code < 200 or response.status_code >= 300:
        retryable = (
            response.status_code >= 500
            or response.status_code == 429
            or _retryable_business_code(business_code)
        )
        detail = f"业务码 {business_code}：{summary}" if business_code is not None else summary
        raise GsiContractError(
            f"GSI_HTTP_{response.status_code}",
            f"GSI 契约调用失败：HTTP {response.status_code}（{url}）：{detail}",
            retryable=retryable,
            status_code=response.status_code,
            response_text=text,
            business_code=business_code,
            summary=summary,
            response_body=parsed,
        )
    if parsed is None:
        raise GsiContractError(
            "GSI_RESPONSE_INVALID",
            f"GSI 契约响应不是 JSON 对象：HTTP {response.status_code}（{url}）：{text[:200]}",
            retryable=True,
            status_code=response.status_code,
            response_text=text,
            summary=summary,
        )
    if business_code not in BUSINESS_SUCCESS_CODES:
        error_code = (
            f"GSI_BUSINESS_{business_code}"
            if business_code is not None
            else "GSI_BUSINESS_CODE_INVALID"
        )
        raise GsiContractError(
            error_code,
            f"GSI 契约返回业务失败：HTTP {response.status_code} code={business_code}（{url}）：{summary}",
            retryable=_retryable_business_code(business_code),
            status_code=response.status_code,
            response_text=text,
            business_code=business_code,
            summary=summary,
            response_body=parsed,
        )
    return GsiContractResponse(
        status_code=response.status_code,
        body=parsed,
        text=text,
        business_code=business_code,
    )


async def get_qc_rules(*, client: httpx.AsyncClient | None = None) -> GsiContractResponse:
    """读取 GSI 规则目录（qc04 的消费口）。

    Args:
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。
    """
    url = f"{_base_url()}{QC_RULES_PATH}"
    return await _send("GET", url, b"", client=client)


async def get_cti_catalog(*, client: httpx.AsyncClient | None = None) -> GsiContractResponse:
    """读取 GSI CTI 目录（接口 02 的消费口）：GET + 空正文签名，不重试。

    Args:
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。

    Returns:
        GsiContractResponse: 成功响应投影（含业务码与解析后的 JSON 对象）。

    Raises:
        GsiContractError: 未配置服务地址/密钥、HTTP 非 2xx、业务码失败或网络超时。
    """
    url = f"{_base_url()}{CTI_CATALOG_PATH}"
    return await _send("GET", url, b"", client=client)


async def get_dec_config(
    version: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float | None = None,
) -> GsiContractResponse:
    """读取 GSI 03 配置快照（预测 01/02 的依赖回查口）：GET + 空正文签名，不重试。

    Args:
        version: 配置版本，须为 64 位小写十六进制（校验并做路径段转义）。
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。
        timeout: 调用级出站超时（秒）；不传沿用 ``GSI_CONTRACT_TIMEOUT``。

    Returns:
        GsiContractResponse: 成功响应投影（含业务码与解析后的 JSON 对象）。

    Raises:
        GsiContractError: 版本格式非法、未配置服务地址/密钥、HTTP 非 2xx、业务码失败或网络超时。
    """
    segment = _dec_segment(
        version,
        pattern=_DEC_VERSION_RE,
        prefix=DEC_CONFIGS_PATH_PREFIX,
        field="version",
    )
    url = f"{_base_url()}{DEC_CONFIGS_PATH_PREFIX}{segment}"
    return await _send("GET", url, b"", client=client, timeout=timeout)


async def get_dec_facts(
    facts_ref: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float | None = None,
) -> GsiContractResponse:
    """读取 GSI 04 事实快照（预测 01/02 的依赖回查口）：GET + 空正文签名，不重试。

    Args:
        facts_ref: 事实引用，须为 UUID（校验并做路径段转义）。
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。
        timeout: 调用级出站超时（秒）；不传沿用 ``GSI_CONTRACT_TIMEOUT``。

    Returns:
        GsiContractResponse: 成功响应投影（含业务码与解析后的 JSON 对象）。

    Raises:
        GsiContractError: 事实引用格式非法、未配置服务地址/密钥、HTTP 非 2xx、业务码失败或网络超时。
    """
    segment = _dec_segment(
        facts_ref,
        pattern=_DEC_FACTS_REF_RE,
        prefix=DEC_FACTS_PATH_PREFIX,
        field="facts_ref",
    )
    url = f"{_base_url()}{DEC_FACTS_PATH_PREFIX}{segment}"
    return await _send("GET", url, b"", client=client, timeout=timeout)


async def post_qc_callback(
    job_id: str,
    body: Mapping[str, Any],
    *,
    callback_url: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> GsiContractResponse:
    """发送 qc03 结果回调；正文按原样序列化一次，签名与发送共用同一份字节。

    Args:
        job_id: 质检任务号，仅用于失败日志定位。
        body: 回调正文（终态、进度与结果投影由调用方拼装）。
        callback_url: 任务自带回调地址；为空时回落 GSI 默认回调路径。
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。
    """
    url = (callback_url or "").strip() or f"{_base_url()}{QC_CALLBACK_PATH}"
    raw = json.dumps(dict(body), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        return await _send("POST", url, raw, client=client)
    except GsiContractError as exc:
        logger.warning("GSI 回调发送失败 job_id={} code={} retryable={}", job_id, exc.code, exc.retryable)
        raise


__all__ = [
    "BUSINESS_SUCCESS_CODES",
    "CTI_CATALOG_PATH",
    "DEC_CONFIGS_PATH_PREFIX",
    "DEC_FACTS_PATH_PREFIX",
    "QC_CALLBACK_PATH",
    "QC_RULES_PATH",
    "GsiContractError",
    "GsiContractResponse",
    "build_http_client",
    "get_cti_catalog",
    "get_dec_config",
    "get_dec_facts",
    "get_qc_rules",
    "post_qc_callback",
]
