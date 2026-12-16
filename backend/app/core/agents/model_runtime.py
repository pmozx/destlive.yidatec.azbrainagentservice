"""模型运行时（三段分居里的「装配」段）：快照、装配报告、取用与关闭。

读表在 ``agents.registry``（带 TTL 与降级），构造在 ``agents.model_builder``；本层只做三件事：

1. **装配快照**：把当前对话行的「可构造性」摊开——哪些模型可用、哪几行失败、默认是哪个。
   失败只跳过该行并记 error，同批其它行照常可用（配置表是运维手填的，一行写错不该让问答宕机）。
   嵌入 / 重排序 / 语音识别的默认行也进报告：只做静态体检（地址为空即不可构造），缺默认行的类型
   单独列出——这几类没有 env 兜底，缺行或不可构造时客户端工厂直接 503（ADR-0009）。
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

from .model_builder import ChatModelBuilder
from .profiles import ModelProfile, filter_config
from .registry import SERVICE_MODEL_TYPES, ModelConfigRow, get_model_config_registry

#: 对话行的取数动作（测试注入替身用）：返回当前启用 + 排序后的对话行
RowsProvider = Callable[[], Awaitable[Sequence[ModelConfigRow]]]
#: 嵌入 / 重排序 / 语音识别默认行的取数动作（测试注入替身用）：缺默认行的类型不出现在结果里
ServiceRowsProvider = Callable[[], Awaitable[Sequence[ModelConfigRow]]]

#: 服务类型中文名：装配报告与客户端 503 文案共用
SERVICE_TYPE_LABELS: dict[str, str] = {"embedding": "向量化", "rerank": "重排序", "asr": "语音识别"}


def service_verdict(row: ModelConfigRow) -> str:
    """嵌入 / 重排序 / 语音识别默认行的静态体检：地址为空即不可构造。

    这几类客户端没有「槽位当模型名」这条路，地址空就只能失败；放在装配期判死，调用方拿到的
    是一句指向配置行的原因，而不是一个连接阶段才爆出来的 ``httpx.InvalidURL``。

    Args:
        row: 该类型的默认行快照。

    Returns:
        str: 不可构造的原因；可构造时为空串。
    """
    if not (row.base_url or "").strip():
        label = SERVICE_TYPE_LABELS.get(row.model_type, row.model_type)
        return f"{label}服务 地址未配置：默认行 {row.key} 的 base_url 为空（配置表 sbp_ai_system_model_config）"
    return ""


@dataclass(frozen=True, slots=True)
class ModelAssemblyReport:
    """一次装配的结果：管理侧回显与排障用。"""

    model_keys: tuple[str, ...] = ()
    failures: dict[str, str] = field(default_factory=dict)
    default_key: str | None = None
    #: 没有启用且 ``is_default`` 行的服务类型（embedding / rerank / asr）：该类型调用直接 503
    missing_defaults: tuple[str, ...] = ()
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
        service_rows_provider: ServiceRowsProvider | None = None,
    ) -> None:
        self._builder = builder or ChatModelBuilder()
        self._rows_provider = rows_provider or _load_chat_rows
        self._service_rows_provider = service_rows_provider or _load_service_rows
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
            ModelAssemblyReport: 可用模型、失败清单、默认键、缺默认行的服务类型与装配时间。
        """
        rows = await self._rows_provider()
        service_rows = await self._service_rows_provider()
        missing = _missing_defaults(service_rows)
        signature = (
            tuple(_row_signature(row) for row in rows),
            tuple(_row_signature(row) for row in service_rows),
            missing,
        )
        if self._signature == signature:
            return self._report
        async with self._lock:
            if self._signature == signature:
                return self._report
            models, failures = self._build_all(rows)
            failures.update({row.key: reason for row in service_rows if (reason := service_verdict(row))})
            default_key = _resolve_default_key(rows, models)
            self._report = ModelAssemblyReport(
                model_keys=tuple(models),
                failures=failures,
                default_key=default_key,
                missing_defaults=missing,
                loaded_at=datetime.now(UTC),
            )
            self._signature = signature
            logger.info(
                "==== 模型装配完成 | 可用={} | 默认={} | 失败={} | 缺默认行={} ====",
                list(models) or "无",
                default_key or "无",
                list(failures) or "无",
                list(missing) or "无",
            )
            return self._report

    def model_for(
        self,
        profile: ModelProfile,
        *,
        overrides: dict[str, Any] | None = None,
        check_verdict: bool = True,
    ) -> BaseChatModel:
        """按用途档案取模型实例。

        Args:
            profile: 调用方解析出的档案（连接方式 + 用途参数）。
            overrides: 单次调用的最后一层覆盖。
            check_verdict: 是否受装配期判死约束。业务取用路径保持默认；管理侧连通性测试传
                ``False``——它就是要真的试一次才知道通不通。

        Returns:
            BaseChatModel: 可直接 ``ainvoke`` / ``astream`` 的实例。

        Raises:
            CustomException: 该模型在装配期已判定不可构造，返回 503 并附原始原因。
        """
        failure = self._report.failures.get(profile.key) if check_verdict else None
        if failure:
            raise CustomException(
                msg=f"模型 {profile.key} 不可用（装配期初始化失败）：{failure}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return self._builder.build(profile, overrides=overrides)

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
    """默认对话取数：让注册表保证快照新鲜，再取其中的对话行。"""
    registry = get_model_config_registry()
    await registry.ensure_loaded()
    return registry.chat_rows()


async def _load_service_rows() -> Sequence[ModelConfigRow]:
    """默认服务取数：嵌入 / 重排序 / 语音识别各自的默认行（与对话行读同一份快照）。"""
    registry = get_model_config_registry()
    await registry.ensure_loaded()
    return registry.service_rows()


def _missing_defaults(service_rows: Sequence[ModelConfigRow]) -> tuple[str, ...]:
    """没有默认行的服务类型（按 ``SERVICE_MODEL_TYPES`` 固定顺序，日志稳定）。"""
    present = {row.model_type for row in service_rows}
    return tuple(model_type for model_type in SERVICE_MODEL_TYPES if model_type not in present)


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
    "ServiceRowsProvider",
    "get_model_runtime",
    "reset_model_runtime",
    "service_verdict",
]
