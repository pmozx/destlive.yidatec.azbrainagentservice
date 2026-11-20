"""聊天模型调用出口：DeepSeek 直连、自建 vLLM、Azure 网关共用同一套请求体。

本模块只剩「怎么调」：一次性、流式、流式带用量三个出口，以及异常归一（可读 503 / 502）。
**模型怎么构造**搬到 ``app.core.agents``（读表 / 构造 / 运行时三段分居），这里只转发档案：

- ``LlmClient.chat_model`` → 运行时按档案给实例（进程级连接池与实例缓存都在构造层）；
- 内容解析统一走 ``app.core.messages``（正文 / 增量 / 推理 / 用量各一份实现）；
- 内网/回环目标不读代理环境变量，由构造层注入 httpx 客户端时处理。

留在此处的理由：一次调用的错误口径（未配置 503、上游故障 502、空回答 502）是调用面的契约，
不该散到构造层；``config``（``run_name`` / ``metadata`` / ``tags``）也只在这里原样透传，
让模型 run 挂回本轮 trace。

注：三个出口是过渡形态——问答生成阶段改为经智能体执行后，它们只剩「直出回退」一个消费者。
"""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import status
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, BaseMessage
from langchain_core.runnables import RunnableConfig

from app.config.setting import settings
from app.core.agents.model_builder import ChatModelBuilder, ModelDefaults, chat_provider
from app.core.agents.model_runtime import get_model_runtime
from app.core.exceptions import CustomException
from app.core.messages import content_delta, content_text, reasoning_delta

if TYPE_CHECKING:  # 仅作类型：运行时不能反向依赖 core.clients（构造层会反向引用本包的代理口径）
    from app.core.agents.profiles import ModelProfile


@dataclass(frozen=True, slots=True)
class ChatStreamChunk:
    """一条流式分片：增量正文 + 推理增量 + （可能为 0 的）累计用量。

    ``reasoning`` 是思考型模型的过程输出（DeepSeek / Qwen 的 ``reasoning_content``、
    Anthropic / Responses 的 reasoning 块），与正文分开上报：它属于「过程」，拼进答案会
    让引用校验与二判看到一堆思考文本，前端也需要单独折叠。

    用量只在流末尾的那一片里给全（OpenAI 兼容服务在 ``stream_options.include_usage``
    打开时的行为），因此调用方应「有值就覆盖、无值就沿用」。
    """

    delta: str = ""
    reasoning: str = ""
    tokens_in: int = 0
    tokens_out: int = 0


def message_text(content: Any) -> str:
    """把消息内容归一为纯文本（兼容旧调用点：等价于 ``content_text``，会去首尾空白）。

    Args:
        content: ``BaseMessage.content`` 原值：字符串或内容块列表。
    """
    return content_text(content)


class LlmClient:
    """聊天模型调用出口；连接参数以档案为准，env 只在档案没写时兜底。"""

    service_name = "LLM 服务"

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        builder: ChatModelBuilder | None = None,
    ) -> None:
        """记录 env 兜底值；不在这里建任何客户端（构造在首次取模型时发生）。

        Args:
            base_url: 档案没写地址时的兜底；``None`` 表示取 settings。
            api_key: 档案没写密钥时的兜底；``None`` 表示取 settings。
            timeout: 档案没写超时时的兜底（秒）；``None`` 表示取 settings。
            max_retries: 档案没写重试次数时的兜底；``None`` 表示取 settings。
            builder: 构造层实例；测试注入假工厂用，**不要**在业务里传。
        """
        self._defaults = ModelDefaults(
            base_url=settings.LLM_BASE_URL if base_url is None else base_url,
            api_key=settings.LLM_API_KEY if api_key is None else api_key,
            timeout=settings.LLM_TIMEOUT if timeout is None else timeout,
            max_retries=max(0, settings.LLM_MAX_RETRIES if max_retries is None else max_retries),
        )
        self._builder = builder

    # ── 内部辅助 ──────────────────────────────────────────────────────

    def chat_model(
        self,
        profile: "ModelProfile",
        *,
        overrides: Mapping[str, Any] | None = None,
    ) -> BaseChatModel:
        """按档案取模型实例（连接参数与默认参数都在档案里，``overrides`` 是最后一层）。

        Args:
            profile: 用途档案。
            overrides: 单次调用的覆盖（如请求指定的 ``max_tokens``），不改连接类参数。

        Raises:
            CustomException: 端点 / 模型名缺失（503），或该模型在装配期已判定不可构造。
        """
        builder = self._builder
        if builder is not None:
            return builder.build(profile, defaults=self._defaults, overrides=overrides)
        return get_model_runtime().model_for(profile, defaults=self._defaults, overrides=overrides)

    async def aclose(self) -> None:
        """关闭注入的独立构造层；未注入时是空操作。

        进程级运行时的连接池由启动表的关停步骤统一释放（``app.startup._close_clients``），
        这里再关一次会让「关一个客户端」变成「关掉所有人共用的池」。
        """
        if self._builder is not None:
            await self._builder.aclose()

    async def chat(
        self,
        messages: Sequence[BaseMessage],
        *,
        profile: "ModelProfile",
        overrides: Mapping[str, Any] | None = None,
        config: RunnableConfig | None = None,
    ) -> str:
        """一次性拿到完整回答（离线批量、评测脚本用）。

        Args:
            messages: 已拼好的标准消息（顺序即最终顺序，本层不重排）。
            profile: 用途档案。
            overrides: 单次调用的覆盖参数。
            config: 追踪配置（``run_name`` / ``metadata`` / ``tags``），原样透传。

        Returns:
            str: 去掉首尾空白的回答正文。

        Raises:
            CustomException: 未配置（503）、上游失败或空回答（502）。
        """
        try:
            message = await self.chat_model(profile, overrides=overrides).ainvoke(
                list(messages), config=config
            )
        except CustomException:
            raise  # 未配置/空回答：本层可读异常原样上抛，别被下面包成 502（与流式同口径）
        except Exception as exc:  # noqa: BLE001 客户端异常统一成可读的 502
            raise self._failure(exc) from exc
        content = content_text(message.content)
        if not content:
            raise CustomException(
                msg=f"{self.service_name} 返回空内容",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        return content

    async def stream_chat(
        self,
        messages: Sequence[BaseMessage],
        *,
        profile: "ModelProfile",
        overrides: Mapping[str, Any] | None = None,
        config: RunnableConfig | None = None,
    ) -> AsyncIterator[str]:
        """按 SSE 增量产出回答片段（前端打字机效果 / 长回答降首字节延迟）。"""
        async for chunk in self.stream_chat_events(
            messages, profile=profile, overrides=overrides, config=config
        ):
            if chunk.delta:
                yield chunk.delta

    async def stream_chat_events(
        self,
        messages: Sequence[BaseMessage],
        *,
        profile: "ModelProfile",
        overrides: Mapping[str, Any] | None = None,
        config: RunnableConfig | None = None,
    ) -> AsyncIterator[ChatStreamChunk]:
        """流式产出「增量正文 + 推理增量 + 用量」：需要落库 token 统计或折叠思考过程的调用方用这个入口。

        Args:
            messages: 已拼好的标准消息（顺序即最终顺序，本层不重排）。
            profile: 用途档案。
            overrides: 单次调用的覆盖参数。
            config: 追踪配置，原样透传给模型调用。

        Raises:
            CustomException: 未配置（503）或上游失败 / 空回答（502）；本层的可读异常原样上抛。
        """
        try:
            stream = self.chat_model(profile, overrides=overrides).astream(
                list(messages), config=config
            )
            async for chunk in stream:
                yield _to_stream_chunk(chunk)
        except CustomException:
            raise
        except Exception as exc:  # noqa: BLE001 流式故障统一成可读的 502
            raise self._failure(exc) from exc

    def _failure(self, exc: Exception) -> CustomException:
        """把 SDK 异常归一成可读的 502（保留原文前 200 字，便于排障）。"""
        return CustomException(
            msg=f"{self.service_name} 调用失败：{type(exc).__name__}: {str(exc)[:200]}",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )


def _to_stream_chunk(chunk: AIMessageChunk) -> ChatStreamChunk:
    """LangChain 增量块 → 业务分片（正文不 strip、推理与正文分列；用量随末片给全）。"""
    usage = getattr(chunk, "usage_metadata", None) or {}
    return ChatStreamChunk(
        delta=content_delta(chunk.content),
        reasoning=reasoning_delta(chunk),
        tokens_in=int(usage.get("input_tokens") or 0),
        tokens_out=int(usage.get("output_tokens") or 0),
    )


__all__ = ["ChatStreamChunk", "LlmClient", "chat_provider", "message_text"]
