"""模型配置表的读取与档案解析（``sbp_ai_system_model_config`` → :class:`ModelProfile`）。

为什么要有注册表这一层：配置表只有十几行，按 key 逐条查会让每轮问答都多一次数据库往返；
但把行缓存成进程级单例又必须能被页面改配置后的下一次刷新看见。折中是**全量快照 + TTL**：
一次取全、进程内按 ``model_config_key`` 索引，``LLM_CONFIG_CACHE_TTL`` 到点后重新拉一次；页面
写完配置则调 :func:`invalidate_model_config_cache` 把快照置为过期（不必等 TTL）。

快照包含全部类型的行（对话 / 嵌入 / 重排序 / 语音识别）：对话行用于取档案，嵌入与重排序行供
``app.core.clients`` 的客户端工厂读默认行（同步工厂拿不到 await，只能读内存快照），语音识别行只存
在快照里供后续 ASR 客户端按默认行取用。
:meth:`ModelConfigRegistry.find` 只认对话行——把一行 embedding 当成对话默认模型，问答会在
第一个请求时变成「模型不存在」。

配置表是模型配置的**唯一真理源**（ADR-0009），没有 env 回落：

1. 取档案必须给出模型键（场景行 ``sbp_ai_system_agent_config.model_config_key``）；
2. 键对应的启用对话行不存在 → :func:`load_profile` 抛 ``LookupError``，调用方把它归为
   「依赖不可用」（503），不静默换成别的模型；
3. 配置表不可用（库连不上 / 表还没建）→ 沿用上一次快照；连快照都没有时所有模型调用
   都按「键不存在」失败，并打 error 留痕。

即：**配置表不是问答链路的加速器，而是它的硬前提**——缺行就该让用户看到可读的 503，
而不是带着另一个模型悄悄答完。
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from app.config.setting import settings
from app.core.database import async_session_factory
from app.core.logger import logger

from .profiles import ModelProfile, build_profile

#: 模型的类型标记（与 ``model_config.model.MODEL_TYPE_*`` 一致；当前 registry 只用前三个，
#: 语音识别 asr 客户端尚未接入，不加入 SERVICE_MODEL_TYPES）：
#: registry 在 core 层，顶层反向 import modules 会把「core → modules → core」串成包级环，
#: 因此这里只保留字符串；tests/core/test_model_registry.py 会断言二者一致。
CHAT_MODEL_TYPE = "chat"
EMBEDDING_MODEL_TYPE = "embedding"
RERANK_MODEL_TYPE = "rerank"
#: 客户端工厂按「该类型默认行」取连接方式的类型清单（对话行按场景键引用，不在内）
SERVICE_MODEL_TYPES: tuple[str, ...] = (EMBEDDING_MODEL_TYPE, RERANK_MODEL_TYPE)


@dataclass(frozen=True, slots=True)
class ModelConfigRow:
    """配置行在进程内的快照（脱离 ORM 会话，避免关连接后再触发懒加载）。"""

    key: str
    name: str
    model_type: str
    model_name: str
    provider: str
    base_url: str
    api_key: str
    defaults: dict[str, Any]
    is_default: bool


class ModelConfigRegistry:
    """配置表全量快照：异步刷新、进程内按 ``model_key`` 索引。"""

    def __init__(self) -> None:
        self._rows: dict[str, ModelConfigRow] = {}
        self._loaded_at = 0.0
        self._loaded_once = False
        self._degraded = False
        self._lock = asyncio.Lock()

    @property
    def filled(self) -> bool:
        """是否已经成功读到过配置行（决定「未命中」要不要告警）。"""
        return bool(self._rows)

    @property
    def size(self) -> int:
        """快照里的行数（启动日志与排障用，不暴露内部字典）。"""
        return len(self._rows)

    @property
    def degraded(self) -> bool:
        """最近一次刷新是否失败（表不可用）：此时快照是上一次读到的内容，可能为空。"""
        return self._degraded

    def find(self, key: str) -> ModelConfigRow | None:
        """按模型标识取**对话**行（嵌入 / 重排序行不参与档案解析）。"""
        row = self._rows.get(key) if key else None
        return row if row is not None and row.model_type == CHAT_MODEL_TYPE else None

    def default_row(self, model_type: str = CHAT_MODEL_TYPE) -> ModelConfigRow | None:
        """该类型里 ``is_default`` 的那一行（对话供管理端回显，嵌入/重排序供客户端工厂）。

        Args:
            model_type: 配置行的 ``model_type``（chat / embedding / rerank / asr）。

        Returns:
            该类型的默认行；没有时 ``None``，由取用方决定 503 或「未就绪」。
        """
        for row in self._rows.values():
            if row.model_type == model_type and row.is_default:
                return row
        return None

    def chat_rows(self) -> list[ModelConfigRow]:
        """快照里的对话行（模型装配只体检对话行；嵌入 / 重排序行只做静态体检）。

        Returns:
            list[ModelConfigRow]: 按读表顺序；调用方不要再过滤类型。
        """
        return [row for row in self._rows.values() if row.model_type == CHAT_MODEL_TYPE]

    def service_rows(self) -> list[ModelConfigRow]:
        """嵌入 / 重排序各自的默认行（可能为空列表）：装配体检对它们只做「能否构造」的静态判定。"""
        rows = [self.default_row(model_type) for model_type in SERVICE_MODEL_TYPES]
        return [row for row in rows if row is not None]

    def invalidate(self) -> None:
        """把快照置为过期：下一次 :meth:`ensure_loaded` 会重新查库。

        只标记不立即刷新：写配置的请求还在事务里，此时重查会读到旧值（提交发生在
        HTTP 层），下一次问答自然会拿到新配置。已缓存的旧行**不清空**，这样即时重查
        失败时仍能回落到上一次可用快照。因为没有 IO，定成同步方法——写成 async 再被
        同步调用会得到一个未 await 的协程，过期标记静默失效。
        """
        self._loaded_once = False
        self._loaded_at = 0.0

    async def ensure_loaded(self) -> None:
        """按 TTL 决定是否需要刷新；并发调用只会有一次真正查库。"""
        ttl = max(0.0, settings.LLM_CONFIG_CACHE_TTL)
        if self._loaded_once and ttl and time.monotonic() - self._loaded_at < ttl:
            return
        async with self._lock:
            if self._loaded_once and ttl and time.monotonic() - self._loaded_at < ttl:
                return
            await self._refresh()

    async def _refresh(self) -> None:
        # 延迟导入：crud 会反过来导入 schema → ``app.core.agents.profiles``，顶层导入会把
        # 「core → modules → core」串成包级环，谁先被导入就决定谁报错（ImportError 位置还很误导）
        from app.modules.system.model_config.crud import SystemModelConfigCRUD

        try:
            async with async_session_factory() as session:
                rows = await SystemModelConfigCRUD(session).list_active()
        except Exception as exc:  # noqa: BLE001 配置表不可用不能让启动或请求在这里抛出
            self._degraded = True
            # 退避：TTL 内不再重试，避免每个请求都在等一次数据库超时
            self._loaded_at = time.monotonic()
            self._loaded_once = True
            if self._rows:
                logger.warning("模型配置表不可用，沿用上一次快照（{} 行）：{}", self.size, exc)
            else:
                # 没有快照就没有模型可用：所有模型调用都会按「键不存在」失败，这里必须留 error
                logger.error("模型配置表不可用且没有快照，模型调用将全部失败（503）：{}", exc)
            return
        self._rows = {
            row.model_config_key: ModelConfigRow(
                key=row.model_config_key,
                name=row.model_config_name,
                model_type=row.model_type or CHAT_MODEL_TYPE,
                model_name=row.model_name,
                provider=row.model_provider or "",
                base_url=row.base_url,
                api_key=row.api_key,
                defaults=dict(row.default_config_json or {}),
                is_default=bool(row.is_default),
            )
            for row in rows
            if row.model_config_key
        }
        self._loaded_at = time.monotonic()
        self._loaded_once = True
        if self._degraded:
            logger.info("模型配置表已恢复，共 {} 行", len(self._rows))
        self._degraded = False


_registry = ModelConfigRegistry()


def get_model_config_registry() -> ModelConfigRegistry:
    """进程级注册表单例。"""
    return _registry


def reset_model_config_registry() -> None:
    """清空快照（测试用：切桩行后不必等 TTL）。"""
    global _registry
    _registry = ModelConfigRegistry()


def invalidate_model_config_cache() -> None:
    """让模型配置快照过期（页面新增/修改/删除后调用，改完即生效）。

    只打标不查库，所以可以同步调用、不必等 IO。注册表还没加载过时是空操作；
    同时让模型运行时的装配快照失效，下一次取模型会按新配置重建。
    """
    _registry.invalidate()
    # 延迟导入：运行时反过来依赖本模块的读表能力，顶层互相 import 会成环
    from .model_runtime import get_model_runtime

    get_model_runtime().invalidate()


async def load_profile(purpose: str, *, key: str) -> ModelProfile:
    """按键解析用途档案：只认配置表，键对应的启用对话行不存在即失败。

    ``key`` 来自场景行（``sbp_ai_system_agent_config.model_config_key``）；没有「默认行兜底」
    这条路——场景行没填键就该在装配期暴露，而不是悄悄用默认模型答完。

    Args:
        purpose: 用途标识，决定超时预算与场景参数。
        key: 模型配置键；不接受空串。

    Returns:
        ModelProfile: 由配置行投影的档案（受装配期判死约束，见 ``model_runtime``）。

    Raises:
        LookupError: 键为空，或配置表里没有该键的启用对话行（含表不可用且无快照）。
    """
    wanted = (key or "").strip()
    if not wanted:
        raise LookupError(f"模型配置键为空（purpose={purpose}）：场景行 sbp_ai_system_agent_config.model_config_key 未填")
    registry = get_model_config_registry()
    await registry.ensure_loaded()
    row = registry.find(wanted)
    if row is None:
        raise LookupError(
            f"模型配置键 {wanted} 不存在、已停用或不是对话模型（配置表 sbp_ai_system_model_config）"
        )

    return build_profile(
        purpose,
        key=row.key,
        model=row.model_name or row.key,
        provider=row.provider,
        base_url=row.base_url,
        api_key=row.api_key,
        model_defaults=row.defaults,
    )


__all__ = [
    "CHAT_MODEL_TYPE",
    "EMBEDDING_MODEL_TYPE",
    "RERANK_MODEL_TYPE",
    "SERVICE_MODEL_TYPES",
    "ModelConfigRegistry",
    "ModelConfigRow",
    "get_model_config_registry",
    "invalidate_model_config_cache",
    "load_profile",
    "reset_model_config_registry",
]
