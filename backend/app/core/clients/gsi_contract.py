"""GSI 契约出站收口（ADR-0013）：语音质检回调与规则目录读取只有这一个实现。

三条硬边界：

1. **不写库**：回调台账（``qc_callback_ledger``）由调用方在模块外维护，本模块只发请求；
2. **不自动重试**：单次失败即抛 :class:`GsiContractError`（带 ``retryable`` 标记），
   是否重试、何时补偿由流水线与后续票决定；
3. **不缓存全局 AsyncClient**：客户端按需建立或由调用方注入，单测通过
   ``httpx.AsyncClient(transport=httpx.MockTransport(...))`` 断开真实网络。

签名与入站同源：同用 :func:`build_signed_headers`；请求正文先序列化成同一份字节，
签名摘要与发送实体不会出现「两次序列化不一样」。
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config.setting import settings
from app.core.clients.base import trust_env_for_url
from app.core.logger import logger
from app.core.security_signature import build_signed_headers

#: GSI 契约出站路径（v3 口径；回调优先使用任务里的 callback_url）
QC_RULES_PATH = "/internal/ai/qc-rules"
QC_CALLBACK_PATH = "/internal/ai/qc-callback"


@dataclass(frozen=True, slots=True)
class GsiContractResponse:
    """一次出站调用的结果投影：状态码、解析后的 JSON 对象（非对象或非 JSON 为 ``None``）与原文。"""

    status_code: int
    body: dict[str, Any] | None
    text: str


class GsiContractError(Exception):
    """出站契约调用失败：``code`` 是稳定分类，``retryable`` 供调用方决定是否补偿。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        response_text: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        self.response_text = response_text


def build_http_client(url: str) -> httpx.AsyncClient:
    """按目标地址构造出站客户端（S2 注入缝：单测替换本函数以挂载假传输层）。

    Args:
        url: 目标地址，决定是否读取系统代理环境变量（内网与回环直连）。
    """
    return httpx.AsyncClient(
        timeout=settings.GSI_CONTRACT_TIMEOUT,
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


async def _send(
    method: str,
    url: str,
    body: bytes,
    *,
    client: httpx.AsyncClient | None = None,
) -> GsiContractResponse:
    """签名并发送一次出站请求；失败统一翻译成 :class:`GsiContractError`，不重试。"""
    secret = _require_secret()
    parts = urlsplit(url)
    headers = build_signed_headers(
        secret,
        client_id=settings.GSI_CONTRACT_CLIENT_ID,
        method=method,
        path=parts.path or "/",
        query=parts.query or "",
        body=body,
    )
    headers["Content-Type"] = "application/json"

    owns_client = client is None
    http_client = client if client is not None else build_http_client(url)
    try:
        response = await http_client.request(method, url, content=body, headers=headers)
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

    if response.status_code < 200 or response.status_code >= 300:
        raise GsiContractError(
            f"GSI_HTTP_{response.status_code}",
            f"GSI 契约调用失败：HTTP {response.status_code}（{url}）：{text[:200]}",
            retryable=response.status_code >= 500 or response.status_code == 429,
            status_code=response.status_code,
            response_text=text,
        )
    return GsiContractResponse(status_code=response.status_code, body=parsed, text=text)


async def get_qc_rules(*, client: httpx.AsyncClient | None = None) -> GsiContractResponse:
    """读取 GSI 规则目录（qc04 的消费口）。

    Args:
        client: 可注入的异步客户端；不传时按地址临时建一个并在返回前关闭。
    """
    url = f"{_base_url()}{QC_RULES_PATH}"
    return await _send("GET", url, b"", client=client)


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
    "QC_CALLBACK_PATH",
    "QC_RULES_PATH",
    "GsiContractError",
    "GsiContractResponse",
    "build_http_client",
    "get_qc_rules",
    "post_qc_callback",
]
