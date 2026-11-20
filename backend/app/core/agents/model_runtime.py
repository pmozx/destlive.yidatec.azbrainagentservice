"""模型运行时（三段分居里的「装配」段）：快照、装配报告、取用与关闭。

读表在 ``agents.registry``（带 TTL 与降级），构造在 ``agents.model_builder``；本层只做三件事：

1. **装配快照**：把当前对话行的「可构造性」摊开——哪些模型可用、哪几行失败、默认是哪个。
   失败只跳过该行并记 error，同批其它行照常可用（配置表是运维手填的，一行写错不该让问答宕机）。
2. **取用**：业务按用途拿档案，本层按档案给实例；配置行已判死的那条直接给可读原因，
   不再重试一次再报一个「上游 502」。
3. **关闭**：让构造层收掉所有 httpx 连接池。

「哪一行能构造」与「这一轮用哪个用途的哪个模型」是两件事：前者是启动期体检（用行自己的
默认参数），后者由调用方的档案决定（用途参数会让缓存键不同，自然得到另一个实例）。
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import status
from langchain_core.language_models import BaseChatModel

from app.core.exceptions import CustomException
from app.core.logger import logger

from .model_builder import ChatModelBuilder, ModelDefaults
from .profiles import ModelProfile, filter_config
from .registry import ModelConfigRow, get_model_config_registry

#: 对话行的取数动作（测试注入替身用）：返回当前启用 + 排序后的对话行
RowsProvider = Callable[[], Awaitable[Sequence[ModelConfigRow]]]


@dataclass(frozen=True, slots=True)
class ModelAssemblyReport:
    """一次装配的结果：管理侧回显与排障用。"""

    model_keys: tuple[str, ...] = ()
    failures: dict[str, str] = field(default_factory=dict)
    default_key: str | None = None
    loaded_at: datetime | None = None


class ModelRuntime:
    """模型运行时的状态与取用：一个进程一个实例（见模块末尾的 ``get_model_runtime``）。

    构造参数是依赖注入点：``builder`` 决定「档案如何变成实例」，``rows_provider`` 决定
    配置行从哪来；测试传替身即可脱离数据库与网络。
    """

    def __init__(
        self,
        *,
        builder: ChatModelBuilder | None = None,
        rows_provider: RowsProvider | None = None,
    ) -> None:
        self._builder = builder or ChatModelBuilder()
        self._rows_provider = rows_provider or _load_chat_rows
        self._report = ModelAssemblyReport()
        self._signature: tuple[Any, ...] | None = None
        self._lock = asyncio.Lock()

    @property
    def report(self) -> ModelAssemblyReport:
        """最近一次装配的结果（只读）。"""
        return self._report

    @property
    def builder(self) -> ChatModelBuilder:
        """构造层实例（调用出口默认借它取模型；不要在业务里直接构造新实例）。"""
        return self._builder

    def invalidate(self) -> None:
        """标记快照过期：下一次 :meth:`ensure_loaded` 会重新体检所有对话行。

        只打标不查库（写配置的请求可能还在事务里），因此是同步方法。
        """
        self._signature = None

    async def ensure_loaded(self) -> ModelAssemblyReport:
        """按当前配置行重建装配快照；行内容没变就不重复构造。

        Returns:
            ModelAssemblyReport: 可用模型、失败清单、默认键与装配时间。
        """
        rows = await self._rows_provider()
        signature = tuple(_row_signature(row) for row in rows)
        if self._signature == signature:
            return self._report
        async with self._lock:
            if self._signature == signature:
                return self._report
            models, failures = self._build_all(rows)
            default_key = _resolve_default_key(rows, models)
            self._report = ModelAssemblyReport(
                model_keys=tuple(models),
                failures=failures,
                default_key=default_key,
                loaded_at=datetime.now(UTC),
            )
            self._signature = signature
            logger.info(
                "==== 模型装配完成 | 可用={} | 默认={} | 失败={} ====",
                list(models) or "无",
                default_key or "无",
                list(failures) or "无",
            )
            return self._report

    def model_for(
        self,
        profile: ModelProfile,
        *,
        defaults: ModelDefaults | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> BaseChatModel:
        """按用途档案取模型实例。

        Args:
            profile: 调用方解析出的档案（连接方式 + 用途参数）。
            defaults: env 兜底值；``None`` 表示现读 settings。
            overrides: 单次调用的最后一层覆盖。

        Returns:
            BaseChatModel: 可直接 ``ainvoke`` / ``astream`` 的实例。

        Raises:
            CustomException: 该模型在装配期已判定不可构造，返回 503 并附原始原因。只约束
                由配置行投影的档案（``profile.from_config``）；纯 env 档案与管理侧连通性
                测试照常尝试——它们要么不看表，要么就是要试一次才知道通不通。
        """
        failure = self._report.failures.get(profile.key)
        if failure and profile.from_config:
            raise CustomException(
                msg=f"模型 {profile.key} 不可用（装配期初始化失败）：{failure}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return self._builder.build(
            profile,
            defaults=defaults or ModelDefaults.from_settings(),
            overrides=overrides,
        )

    async def aclose(self) -> None:
        """关闭构造层的连接池（应用关停时调用，幂等）。"""
        await self._builder.aclose()

    def _build_all(self, rows: Sequence[ModelConfigRow]) -> tuple[dict[str, BaseChatModel], dict[str, str]]:
        """逐行体检：单行失败只记进失败清单，不影响同批其它行。"""
        models: dict[str, BaseChatModel] = {}
        failures: dict[str, str] = {}
        for row in rows:
            try:
                models[row.key] = self._builder.build(_row_profile(row))
            except Exception as e:  # noqa: BLE001 单行配置写错不能拖垮整批装配
                failures[row.key] = f"{type(e).__name__}: {e}"
                logger.error("模型 {} 初始化失败，已跳过（其它模型不受影响）: {}", row.key, e)
        return models, failures


def _row_profile(row: ModelConfigRow) -> ModelProfile:
    """配置行 → 体检用档案：只带行自己的默认参数，不掺任何用途口径。"""
    return ModelProfile(
        purpose="",
        key=row.key,
        model=row.model_name or row.key,
        provider=row.provider or "openai",
        base_url=row.base_url,
        api_key=row.api_key,
        params=filter_config(row.defaults, source=row.key),
    )


def _row_signature(row: ModelConfigRow) -> tuple[Any, ...]:
    """行的内容指纹：任何影响构造的字段一变，快照就得重建。"""
    return (
        row.key,
        row.model_name,
        row.provider,
        row.base_url,
        row.api_key,
        json.dumps(row.defaults, sort_keys=True, ensure_ascii=False, default=str),
        row.is_default,
    )


def _resolve_default_key(rows: Sequence[ModelConfigRow], models: dict[str, BaseChatModel]) -> str | None:
    """默认键必须指向真正建成的模型：默认行失败时退到第一条可用的。"""
    for row in rows:
        if row.is_default and row.key in models:
            return row.key
    return next(iter(models), None)


async def _load_chat_rows() -> Sequence[ModelConfigRow]:
    """默认取数：让注册表保证快照新鲜，再取其中的对话行。"""
    registry = get_model_config_registry()
    await registry.ensure_loaded()
    return registry.chat_rows()


_runtime = ModelRuntime()


def get_model_runtime() -> ModelRuntime:
    """进程级模型运行时（启动体检、按用途取模型、关停收池都走它）。"""
    return _runtime


def reset_model_runtime() -> None:
    """换一份全新的运行时（测试用：切桩配置行后不必等快照过期）。"""
    global _runtime
    _runtime = ModelRuntime()


__all__ = [
    "ModelAssemblyReport",
    "ModelRuntime",
    "RowsProvider",
    "get_model_runtime",
    "reset_model_runtime",
]
