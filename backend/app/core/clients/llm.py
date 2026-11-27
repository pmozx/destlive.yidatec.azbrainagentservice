"""LLM 调用面：按档案取模型实例，并给出一处调用的错误口径。

**模型怎么构造**在 ``app.core.agents``（读表 / 构造 / 运行时三段分居），这里只做两件事：

- ``LlmClient.chat_model`` → 运行时按档案给实例（进程级连接池与实例缓存都在构造层）；
- ``model_failure`` / ``empty_answer`` → 一次调用的错误口径（上游故障 502、空回答 502；
  未配置 503 由构造层给出）。它是**调用面的契约**：生成接缝、FAQ 提取、连通性测试
  都靠它给出同一句话，不该各自写一份。

档案里的连接方式来自配置表行，本层没有任何 env 兜底（ADR-0009）。

## 为什么不再有「取完整回答 / 取流式分片」的专用出口

调用方一律用框架标准接口（``model.ainvoke`` / ``model.astream``）加
``app.core.messages`` 的共享解析函数。包一层就等于制造第二条解析路径：正文 strip 与
不 strip 的差别，足以让落库正文和前端看到的对不上。

内网/回环目标不读代理环境变量，由构造层注入 httpx 客户端时处理。
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import status
from langchain_core.language_models import BaseChatModel

from app.core.agents.model_builder import ChatModelBuilder, chat_provider
from app.core.agents.model_runtime import get_model_runtime
from app.core.exceptions import CustomException

if TYPE_CHECKING:  # 仅作类型：运行时不能反向依赖 core.clients（构造层会反向引用本包的代理口径）
    from app.core.agents.profiles import ModelProfile

#: 报错文案里的服务名：与构造层（``ChatModelBuilder``）保持一致
_SERVICE_NAME = "LLM 服务"


def model_failure(exc: Exception) -> CustomException:
    """把模型调用异常归一成可读的 502（保留原文前 200 字，便于排障）。

    Args:
        exc: 上游 SDK 抛出的原始异常。

    Returns:
        CustomException: 带服务名与异常类型的可读 502。
    """
    return CustomException(
        msg=f"{_SERVICE_NAME} 调用失败：{type(exc).__name__}: {str(exc)[:200]}",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


def empty_answer() -> CustomException:
    """模型返回空正文时的可读 502：空答案不入落库，也不冒充「模型没答」。

    Returns:
        CustomException: 可直接上抛的 502。
    """
    return CustomException(msg=f"{_SERVICE_NAME} 返回空内容", status_code=status.HTTP_502_BAD_GATEWAY)


class LlmClient:
    """聊天模型调用面；连接参数全在档案里，本层不持任何配置。"""

    def __init__(self, *, builder: ChatModelBuilder | None = None) -> None:
        """不在这里建任何客户端（构造在首次取模型时发生）。

        Args:
            builder: 构造层实例；测试注入假工厂用，**不要**在业务里传。
        """
        self._builder = builder

    def chat_model(
        self,
        profile: "ModelProfile",
        *,
        overrides: Mapping[str, Any] | None = None,
        check_verdict: bool = True,
    ) -> BaseChatModel:
        """按档案取模型实例（连接参数与默认参数都在档案里，``overrides`` 是最后一层）。

        Args:
            profile: 用途档案（由配置行投影而来）。
            overrides: 单次调用的覆盖（如请求指定的 ``max_tokens``），不改连接类参数。
            check_verdict: 是否受装配期判死约束；管理侧连通性测试传 ``False``。

        Raises:
            CustomException: 端点 / 模型名缺失（503），或该模型在装配期已判定不可构造。
        """
        builder = self._builder
        if builder is not None:
            return builder.build(profile, overrides=overrides)
        return get_model_runtime().model_for(profile, overrides=overrides, check_verdict=check_verdict)

    async def aclose(self) -> None:
        """关闭注入的独立构造层；未注入时是空操作。

        进程级运行时的连接池由启动表的关停步骤统一释放（``app.startup._close_clients``），
        这里再关一次会让「关一个客户端」变成「关掉所有人共用的池」。
        """
        if self._builder is not None:
            await self._builder.aclose()


__all__ = ["LlmClient", "chat_provider", "empty_answer", "model_failure"]
