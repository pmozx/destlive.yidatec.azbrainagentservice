"""档案 → chat 模型实例（三段分居里的「构造」段）。

分工：``agents.registry`` 读表、本层把档案翻译成厂商客户端、``agents.model_runtime`` 管快照与
装配报告。本层不读库、不碰 ``app.state``，也不决定「这一轮该用哪个模型」——那是调用方的用途。

**实例缓存**按「provider（归一后）+ 模型名 + 端点 + 密钥指纹 + 全部构造参数」分桶：任一项不同
就是另一份请求配置，复用会让后一次调用静默改掉前一次的设定。连接池按「端点 + 超时」分桶，
进程关停时统一关闭。

**与 py03 的刻意差异**：那边 ``base_url`` / ``api_key`` 空串表示「不下发」；这边保留 env 兜底
（档案没写就用 ``LLM_BASE_URL`` / ``LLM_API_KEY``），因为既有部署把连接方式放在 env 里。
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import status
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.config.setting import settings
from app.core.exceptions import CustomException

from .profiles import ModelProfile

#: 「本地部署 / OpenAI 兼容」的 provider 写法：它们与 OpenAI 的差别只在地址、不在协议，
#: 直接当 ``model_provider`` 传给 ``init_chat_model`` 会因为不认识这个名字而报错。
_OPENAI_COMPATIBLE_PROVIDERS: frozenset[str] = frozenset(
    {
        "local",
        "vllm",
        "sglang",
        "tei",
        "xinference",
        "llamacpp",
        "llama.cpp",
        "lmstudio",
        "openai_compatible",
        "openai-compatible",
    }
)


def chat_provider(provider: str) -> str:
    """``model_provider`` → ``init_chat_model`` 认识的值（本地部署归一成 OpenAI 兼容）。

    本地自建服务（vLLM / llama.cpp / SGLang / TEI / Xinference / LM Studio）都提供
    ``/v1/chat/completions``，协议与 OpenAI 相同，但 ``init_chat_model`` 只认框架内置的
    provider 名——把 ``local`` / ``vllm`` 直接透传会抛 ``ValueError: Unsupported model_provider``。
    Ollama 协议不同，必须原样保留；其余未知值也照旧透传（让框架报出自己认识的那批名称）。

    Args:
        provider: 配置表里的 ``model_provider``，允许为空。

    Returns:
        str: 归一后的 provider；空值按 OpenAI 兼容处理。
    """
    value = (provider or "").strip().lower()
    if not value:
        return "openai"
    return "openai" if value in _OPENAI_COMPATIBLE_PROVIDERS else value


@dataclass(frozen=True, slots=True)
class ModelDefaults:
    """档案没写连接方式时的兜底：env 的地址 / 密钥 / 超时 / 重试。"""

    base_url: str
    api_key: str
    timeout: float
    max_retries: int

    @classmethod
    def from_settings(cls) -> "ModelDefaults":
        """取当前配置里的兜底值（每次读 settings，热改配置与测试都能看见新值）。"""
        return cls(
            base_url=settings.LLM_BASE_URL,
            api_key=settings.LLM_API_KEY,
            timeout=settings.LLM_TIMEOUT,
            max_retries=settings.LLM_MAX_RETRIES,
        )


class ChatModelBuilder:
    """按档案创建可复用的 chat 客户端。

    ``model_factory`` 是构造注入点：测试传假工厂即可断言「下发了哪些参数」，
    生产用模块级默认值（``init_chat_model``）。
    """

    service_name = "LLM 服务"

    def __init__(self, model_factory: Any = None) -> None:
        # 默认在这里现取模块级 ``init_chat_model``：测试先猴补再构造，才能换掉真实工厂
        self._model_factory = model_factory or init_chat_model
        # 模型实例与连接池都按分桶键缓存；关停时统一释放
        self._models: dict[tuple[Any, ...], BaseChatModel] = {}
        self._http_clients: dict[tuple[str, float], httpx.AsyncClient] = {}

    def build(
        self,
        profile: ModelProfile,
        *,
        defaults: ModelDefaults | None = None,
        overrides: Mapping[str, Any] | None = None,
    ) -> BaseChatModel:
        """把档案翻译成模型实例（同参数复用，参数不同就是另一份请求配置）。

        Args:
            profile: 用途档案；连接方式优先取它，没写才用 ``defaults``。
            defaults: env 兜底值，``None`` 表示现读 settings。
            overrides: 单次调用的最后一层覆盖（如请求指定的 ``max_tokens``）。

        Returns:
            BaseChatModel: 可直接 ``ainvoke`` / ``astream`` 的实例。

        Raises:
            CustomException: 端点或模型名缺失，返回 503 并指明该配哪个变量。
        """
        base = defaults or ModelDefaults.from_settings()
        endpoint = (profile.base_url or base.base_url).rstrip("/")
        api_key = profile.api_key or base.api_key
        if not endpoint:
            raise CustomException(
                msg=(
                    f"{self.service_name} 地址未配置：模型 {profile.label} 既没有配置表 base_url，"
                    "也没有 env 的 LLM_BASE_URL"
                ),
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if not profile.model:
            raise CustomException(
                msg="LLM 模型名称未配置（配置表 model_name 与 env 的 LLM_MODEL 都为空）",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        params: dict[str, Any] = dict(profile.params)
        params.update(overrides or {})
        timeout = float(params.pop("timeout", 0) or base.timeout)
        params["timeout"] = timeout
        params.setdefault("max_retries", base.max_retries)

        provider = chat_provider(profile.provider)
        cache_key = (
            provider,
            profile.model,
            endpoint,
            _digest(api_key),
            json.dumps(params, sort_keys=True, ensure_ascii=False, default=str),
        )
        cached = self._models.get(cache_key)
        if cached is not None:
            return cached

        http_client = self._http_clients.get((endpoint, timeout))
        if http_client is None:
            http_client = httpx.AsyncClient(
                timeout=timeout,
                trust_env=_trust_env_for_url(endpoint),
            )
            self._http_clients[(endpoint, timeout)] = http_client
        client = self._model_factory(
            profile.model,
            # 只能用通用入口选模型：厂商类（ChatOpenAI / AzureChatOpenAI）不落在业务代码里
            model_provider=provider,
            # 私有化 vLLM 常不带密钥，而 OpenAI SDK 不允许空 key（不是密钥校验，只是必填占位）
            api_key=api_key or "not-needed",
            base_url=endpoint,
            streaming=True,
            # 末帧带 usage（映射到 usage_metadata），落库 token 统计依赖它
            stream_usage=True,
            http_async_client=http_client,
            **params,
        )
        self._models[cache_key] = client
        return client

    async def aclose(self) -> None:
        """关闭所有端点底层的 httpx 连接池（应用关停时统一调用，幂等）。"""
        for http_client in self._http_clients.values():
            await http_client.aclose()
        self._http_clients.clear()
        self._models.clear()


def _trust_env_for_url(url: str) -> bool:
    """内网 / 回环目标不读代理环境变量（自建 vLLM 被 ``HTTP_PROXY`` 劫持就只剩 502）。

    Args:
        url: 目标端点。

    Returns:
        bool: 能否信任 ``HTTP_PROXY`` / ``HTTPS_PROXY`` 等环境变量。
    """
    from app.core.clients.base import trust_env_for_url

    return trust_env_for_url(url)


def _digest(secret: str) -> str:
    """密钥指纹：缓存键里不直接放明文，异常与调试输出不会被顺带带出去。"""
    return hashlib.sha256(secret.encode()).hexdigest()[:12] if secret else ""


__all__ = ["ChatModelBuilder", "ModelDefaults", "chat_provider"]
