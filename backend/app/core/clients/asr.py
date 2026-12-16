"""语音识别（ASR）客户端：抽象接口 + OpenAI 兼容 ``/audio/transcriptions`` 实现。

约定：

1. **业务层只依赖统一转写结果**：调用方拿到 :class:`AsrResult`（至少含转写全文 ``text``），
   不接触厂商协议细节；未来接入其他厂商时只在 :func:`create_asr_client` 里补适配器；
2. **连接方式只来自配置表默认 ``asr`` 行**（ADR-0009）：没有默认行或该行不可构造时
   :func:`app.core.clients.get_asr_client` 按依赖不可用（503）失败，本层没有 env 兜底；
3. **超时与重试参数取配置行 ``default_config_json``**，未配时用模块内置保底值；
4. 实例应当长期复用（见 :func:`app.core.clients.get_asr_client`），关停由
   :func:`app.core.clients.close_clients` 统一 ``aclose``；模型配置页连通性测试也复用本客户端。
"""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import status

from app.core.exceptions import CustomException

from .base import trust_env_for_url

#: 内置保底值（配置行 ``default_config_json`` 没写时才用）：与模型配置新建行的默认模板一致
DEFAULT_TIMEOUT_SECONDS: float = 120.0
DEFAULT_MAX_RETRIES: int = 2
#: OpenAI 兼容语音转写路径：拼在 ``base_url`` 之后（与 ``/v1/embeddings`` 同一约定）
ASR_TRANSCRIPTIONS_PATH: str = "/audio/transcriptions"

#: 可重试的 HTTP 状态：限流与上游临时故障，其余 4xx 视为配置 / 请求问题立即失败
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

#: 本地部署的推理服务（vLLM / llama.cpp / Xinference…）常用 OpenAI 兼容转写协议，
#: provider 填这些名字时统一归一成 openai；未来接入其他厂商再在工厂里扩展分派
_OPENAI_COMPATIBLE_PROVIDERS: frozenset[str] = frozenset(
    {
        "local",
        "vllm",
        "sglang",
        "xinference",
        "llamacpp",
        "llama.cpp",
        "lmstudio",
        "openai_compatible",
        "openai-compatible",
    }
)

_CONTENT_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}


@dataclass(frozen=True, slots=True)
class AsrResult:
    """一次语音转写的统一结果：至少包含转写全文，``raw`` 保留厂商原始响应供排障。"""

    text: str
    raw: dict[str, Any] = field(default_factory=dict)


class AsrError(Exception):
    """语音识别调用失败（网络、HTTP 非 2xx、响应结构异常）。"""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AsrClient(ABC):
    """语音识别客户端抽象：业务层只调用 :meth:`transcribe` 与 :meth:`aclose`。"""

    @abstractmethod
    async def transcribe(
        self,
        audio: bytes | Path | str,
        *,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> AsrResult:
        """转写一段音频，返回统一结果。

        Args:
            audio: 音频字节或本地文件路径（``Path`` / ``str``）。
            filename: 上传文件名；为空时按音频来源推导。
            content_type: 上传的 Content-Type；为空时按扩展名推导。

        Returns:
            AsrResult: 含转写全文 ``text`` 的统一结果。

        Raises:
            AsrError: 调用失败或响应结构异常。
            CustomException: 服务地址 / 模型名未配置（503）。
        """

    async def aclose(self) -> None:
        """关闭自有连接池（默认无连接池，具体实现按需覆盖）。"""


def asr_provider(provider: str) -> str:
    """``model_provider`` → ASR 协议名：空值与 OpenAI 兼容别名统一归一成 ``openai``。

    Args:
        provider: 配置表里的 ``model_provider``，允许为空。

    Returns:
        str: 归一后的协议名；空值按 OpenAI 兼容处理。
    """
    value = (provider or "").strip().lower()
    if not value:
        return "openai"
    return "openai" if value in _OPENAI_COMPATIBLE_PROVIDERS else value


class OpenAiCompatibleAsrClient(AsrClient):
    """OpenAI 兼容语音识别客户端：``POST {base_url}/audio/transcriptions``（multipart model + file）。"""

    service_name = "语音识别服务"

    def __init__(
        self,
        base_url: str,
        *,
        provider: str = "openai",
        api_key: str = "",
        model: str,
        timeout: float | None = None,
        max_retries: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """按配置行构造：地址与模型名必填，其余没写就用内置保底值。

        Args:
            base_url: 配置行的 ``base_url``；允许为空串（管理侧测试未保存的行），调用时 503。
            provider: 配置行归一后的协议名（当前仅支持 openai）。
            api_key: 配置行的 ``api_key``；为空按「服务不校验密钥」处理。
            model: 传给服务的模型名。
            timeout: 单次转写请求超时（秒）。
            max_retries: 可重试失败后的重试次数。
            transport: 可选的 httpx 传输层（测试注入 ``MockTransport`` 用）。
        """
        self.base_url = (base_url or "").strip().rstrip("/")
        self.provider = (provider or "openai").strip().lower()
        self.api_key = api_key or ""
        self.model = (model or "").strip()
        self.timeout = timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS
        self.max_retries = max(0, DEFAULT_MAX_RETRIES if max_retries is None else max_retries)
        self._transport = transport
        self._http: httpx.AsyncClient | None = None

    @property
    def endpoint(self) -> str:
        """转写请求地址：``base_url`` 拼上 ``/audio/transcriptions``。"""
        return f"{self.base_url}{ASR_TRANSCRIPTIONS_PATH}"

    def _client(self) -> httpx.AsyncClient:
        """惰性构造 httpx 客户端并做配置前置校验。"""
        if not self.base_url:
            raise CustomException(
                msg=(
                    f"{self.service_name} 地址未配置：配置表 sbp_ai_system_model_config "
                    "默认 asr 行的 base_url 为空"
                ),
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if not self.model:
            raise CustomException(
                msg=f"{self.service_name} 模型名称未配置：配置表默认 asr 行的 model_name 为空",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if self._http is None:
            headers: dict[str, str] = {}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            self._http = httpx.AsyncClient(
                timeout=self.timeout,
                headers=headers,
                trust_env=trust_env_for_url(self.base_url),
                transport=self._transport,
            )
        return self._http

    def _file_source(
        self,
        audio: bytes | Path | str,
        filename: str | None,
        content_type: str | None,
    ) -> tuple[bytes | Path, str, str]:
        """归一音频输入：返回待发送的内容（字节或路径）、文件名与 Content-Type。"""
        if isinstance(audio, (bytes, bytearray)):
            data = bytes(audio)
            guessed = filename or "audio.wav"
            return data, guessed, content_type or _content_type_for_name(guessed)
        path = Path(audio)
        guessed = filename or path.name or "audio.wav"
        return path, guessed, content_type or _content_type_for_name(guessed)

    async def _post_once(
        self,
        client: httpx.AsyncClient,
        source: bytes | Path,
        filename: str,
        content_type: str,
    ) -> httpx.Response:
        """发送一次 multipart 转写请求；路径来源每次重新打开文件句柄以支持重试。"""
        if isinstance(source, Path):
            with source.open("rb") as handle:
                return await client.post(
                    self.endpoint,
                    data={"model": self.model},
                    files={"file": (filename, handle, content_type)},
                    timeout=self.timeout,
                )
        return await client.post(
            self.endpoint,
            data={"model": self.model},
            files={"file": (filename, source, content_type)},
            timeout=self.timeout,
        )

    async def transcribe(
        self,
        audio: bytes | Path | str,
        *,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> AsrResult:
        """调用 OpenAI 兼容转写接口，按指数退避重试可重试失败。

        Args:
            audio: 音频字节或本地文件路径。
            filename: 上传文件名；为空时按音频来源推导。
            content_type: 上传的 Content-Type；为空时按扩展名推导。

        Returns:
            AsrResult: 含转写全文 ``text`` 的统一结果。

        Raises:
            AsrError: 网络失败、HTTP 非 2xx 或响应不是含 ``text`` 字符串的 JSON 对象。
            CustomException: 服务地址或模型名未配置（503）。
        """
        client = self._client()
        source, upload_name, upload_type = self._file_source(audio, filename, content_type)
        last_error: str = "未知原因"
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = await self._post_once(client, source, upload_name, upload_type)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                last_status = None
                if attempt < self.max_retries:
                    await asyncio.sleep(min(2**attempt * 0.5, 4.0))
                    continue
                raise AsrError(f"语音转写请求失败：{last_error}") from exc
            if response.status_code >= 400:
                last_status = response.status_code
                last_error = f"语音转写调用失败（HTTP {response.status_code}）：{response.text[:200]}"
                if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    await asyncio.sleep(min(2**attempt * 0.5, 4.0))
                    continue
                raise AsrError(last_error, status_code=response.status_code)
            return _parse_result(response)
        raise AsrError(last_error, status_code=last_status)

    async def aclose(self) -> None:
        """关闭自有 httpx 连接池（应用关停或配置变更重置时调用）。"""
        if self._http is not None:
            await self._http.aclose()
            self._http = None


def _content_type_for_name(filename: str) -> str:
    """按文件扩展名推导音频 Content-Type；未知类型回落 ``application/octet-stream``。"""
    return _CONTENT_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")


def _parse_result(response: httpx.Response) -> AsrResult:
    """解析转写响应：必须是含字符串 ``text`` 的 JSON 对象。"""
    try:
        payload = response.json()
    except ValueError as exc:
        raise AsrError(
            f"语音转写返回非 JSON 响应（HTTP {response.status_code}）：{response.text[:200]}",
            status_code=response.status_code,
        ) from exc
    if not isinstance(payload, Mapping):
        raise AsrError(
            "语音转写返回结构异常：期望 JSON 对象",
            status_code=response.status_code,
        )
    text = payload.get("text")
    if not isinstance(text, str):
        raise AsrError(
            "语音转写返回结构异常：缺少字符串 text 字段",
            status_code=response.status_code,
        )
    return AsrResult(text=text, raw=dict(payload))


def create_asr_client(
    *,
    base_url: str,
    provider: str = "",
    api_key: str = "",
    model: str,
    timeout: float | None = None,
    max_retries: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsrClient:
    """按配置行与 ``model_provider`` 分派构造 ASR 客户端。

    当前空值与 ``openai``（及本地 OpenAI 兼容别名）走 :class:`OpenAiCompatibleAsrClient`；
    其他厂商名按依赖不可用（503）失败，未来接入新厂商时在这里补对应实现。

    Args:
        base_url: 配置行的 ``base_url``。
        provider: 配置行的 ``model_provider``，允许为空。
        api_key: 配置行的 ``api_key``，允许为空。
        model: 传给服务的模型名。
        timeout: 单次转写请求超时（秒）；为空用内置保底值。
        max_retries: 可重试失败后的重试次数；为空用内置保底值。
        transport: 可选的 httpx 传输层（测试注入用）。

    Returns:
        AsrClient: 按 provider 选出的语音识别客户端实例。

    Raises:
        CustomException: provider 暂无适配实现（503）。
    """
    normalized = asr_provider(provider)
    if normalized == "openai":
        return OpenAiCompatibleAsrClient(
            base_url,
            provider=normalized,
            api_key=api_key,
            model=model,
            timeout=timeout,
            max_retries=max_retries,
            transport=transport,
        )
    raise CustomException(
        msg=(
            f"语音识别服务 初始化失败（provider={provider}）：暂不支持的协议，"
            "当前仅支持 OpenAI 兼容实现"
        ),
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


__all__ = [
    "ASR_TRANSCRIPTIONS_PATH",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "AsrClient",
    "AsrError",
    "AsrResult",
    "OpenAiCompatibleAsrClient",
    "asr_provider",
    "create_asr_client",
]
