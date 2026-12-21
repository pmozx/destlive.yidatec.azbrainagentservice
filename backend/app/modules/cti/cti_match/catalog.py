"""CTI 目录进程内快照与刷新生命周期（ADR-0016）。

四条边界：

1. **进程内不落库**：目录副本与条目向量只存在本模块的不可变快照里，不建表、不写
   pgvector、不写 ``sbp_ai_kb_chunk.embedding``；
2. **单飞后台刷新**：5 分钟节拍内复用快照，节拍到期或快照不可用时只触发一个在途
   后台任务，在线请求立即拿到旧副本（或不等待直接按不可用返回）；
3. **失败保留旧副本**：单轮最多 ``CTI_CATALOG_FETCH_ATTEMPTS`` 次尝试并带退避；
   T-18 校验任一不满足整批拒收并计入重试；旧副本自上次成功获取起超过
   ``CTI_CATALOG_MAX_STALE_SECONDS`` 才按不可用处理；
4. **合规**：日志只记总数、版本、耗时与错误分类，不记目录文本与条目原值。
"""

import asyncio
import time
from array import array
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from app.config.setting import settings
from app.core.clients import get_embedding_client, gsi_contract
from app.core.logger import logger

from .matcher import build_entry_text
from .schema import CtiCatalogEntry, CtiCatalogSnapshot

#: T-18 约定的七个目录字段（每条必须全部存在且为字符串）
CATALOG_FIELDS: tuple[str, ...] = (
    "info_id",
    "app_name",
    "description",
    "cti",
    "category",
    "sub_category",
    "configuration_item",
)

#: 接口 02 外层业务码（契约口径严格为 200，不接受 0）
_SUCCESS_CODE = 200

_snapshot: CtiCatalogSnapshot | None = None
_refresh_lock = asyncio.Lock()
_inflight: asyncio.Task[None] | None = None
_revision = 0


class _RefreshAttemptError(Exception):
    """单次刷新尝试失败：携带错误分类与不含目录原文的定位说明。"""

    def __init__(self, category: str, detail: str, *, retryable: bool = True) -> None:
        super().__init__(detail)
        self.category = category
        self.detail = detail
        self.retryable = retryable


def reset_cti_catalog_cache() -> None:
    """清空进程内 CTI 目录快照、版本号与在途刷新（测试隔离用）。"""
    global _snapshot, _refresh_lock, _inflight, _revision
    task = _inflight
    _snapshot = None
    _refresh_lock = asyncio.Lock()
    _inflight = None
    _revision = 0
    if task is not None and not task.done():
        task.cancel()


def usable_snapshot() -> CtiCatalogSnapshot | None:
    """取当前可用目录快照，并按生命周期判据触发后台刷新。

    无快照或旧副本距上次成功拉取超过 ``CTI_CATALOG_MAX_STALE_SECONDS``（默认
    1800 秒）时返回 ``None``，同时在后台触发单飞刷新（不等待）；快照仍可用但
    距 ``fetched_mono`` 已超过 ``CTI_CATALOG_REFRESH_SECONDS``（默认 300 秒，
    ``<=0`` 表示每次请求）时立即返回旧快照并触发后台刷新。有效空目录返回
    ``entries == ()`` 的非 ``None`` 快照，供调用方区分「不可用」与「空目录」。

    Returns:
        CtiCatalogSnapshot | None: 可用快照；无有效副本时为 ``None``。
    """
    snapshot = _snapshot
    if snapshot is None:
        schedule_refresh(force=True)
        return None
    age_seconds = (datetime.now(timezone.utc) - snapshot.fetched_at).total_seconds()
    if age_seconds > float(settings.CTI_CATALOG_MAX_STALE_SECONDS):
        schedule_refresh(force=True)
        return None
    if _refresh_due(snapshot, time.monotonic()):
        schedule_refresh()
    return snapshot


def schedule_refresh(*, force: bool = False) -> asyncio.Task[None] | None:
    """触发单飞后台全量刷新；已有在途刷新时直接复用该任务。

    Args:
        force: 为 True 时忽略 5 分钟节拍强制刷新；默认仅在无快照或节拍到期时触发。

    Returns:
        asyncio.Task[None] | None: 在途刷新任务；已有任务时返回既有任务，
        当前无需刷新时返回 ``None``。
    """
    global _inflight
    current = _inflight
    if current is not None and not current.done():
        return current
    if not force and not _refresh_due(_snapshot, time.monotonic()):
        return None
    task = asyncio.create_task(_refresh_in_background())
    _inflight = task
    return task


async def refresh_catalog() -> CtiCatalogSnapshot | None:
    """向 GSI 拉取 CTI 目录并原子替换进程内快照（单飞 + 最多重试 + 保留旧副本）。

    单轮最多 ``CTI_CATALOG_FETCH_ATTEMPTS`` 次尝试（默认 3），每次失败后按
    ``CTI_CATALOG_RETRY_BACKOFF_SECONDS`` 线性退避；非可重试出站错误（如 401）
    立即终止本轮。任一 T-18 校验失败整批拒收并计入重试；向量条数或维度与条目
    不一致视为刷新失败。任何失败都保留旧快照并告警，不向调用方抛出业务异常
    （被取消时 ``CancelledError`` 正常向上传播）。

    Returns:
        CtiCatalogSnapshot | None: 刷新成功后的新快照；全部尝试失败时为 ``None``。
    """
    global _snapshot, _revision
    current_task = asyncio.current_task()
    existing = _inflight
    if existing is not None and existing is not current_task and not existing.done():
        await existing
        return _snapshot

    async with _refresh_lock:
        started_mono = time.monotonic()
        attempts = max(1, int(settings.CTI_CATALOG_FETCH_ATTEMPTS))
        backoff = max(0.0, float(settings.CTI_CATALOG_RETRY_BACKOFF_SECONDS))
        last_category = "unknown"
        last_detail = ""
        for attempt in range(1, attempts + 1):
            try:
                response = await gsi_contract.get_cti_catalog()
                entries = _parse_catalog_payload(response.body)
                vectors = await _embed_entries(entries) if entries else ()
                revision = _revision + 1
                snapshot = CtiCatalogSnapshot(
                    entries=entries,
                    vectors=vectors,
                    fetched_at=datetime.now(timezone.utc),
                    fetched_mono=time.monotonic(),
                    revision=revision,
                )
                _snapshot = snapshot
                _revision = revision
                elapsed_ms = (time.monotonic() - started_mono) * 1000
                logger.info(
                    "CTI 目录刷新成功：total={} revision={} elapsed_ms={:.0f}",
                    len(entries),
                    revision,
                    elapsed_ms,
                )
                return snapshot
            except gsi_contract.GsiContractError as exc:
                last_category = "gsi_error"
                last_detail = exc.code
                logger.warning(
                    "CTI 目录拉取失败：attempt={}/{} code={} retryable={}",
                    attempt,
                    attempts,
                    exc.code,
                    exc.retryable,
                )
                if not exc.retryable:
                    break
            except _RefreshAttemptError as exc:
                last_category = exc.category
                last_detail = exc.detail
                logger.warning(
                    "CTI 目录刷新尝试失败：attempt={}/{} category={} detail={}",
                    attempt,
                    attempts,
                    exc.category,
                    exc.detail,
                )
                if not exc.retryable:
                    break
            if attempt < attempts:
                await asyncio.sleep(backoff * attempt)
        elapsed_ms = (time.monotonic() - started_mono) * 1000
        logger.warning(
            "CTI 目录刷新失败，保留旧副本：attempts={} category={} detail={} elapsed_ms={:.0f} revision={}",
            attempts,
            last_category,
            last_detail,
            elapsed_ms,
            _revision,
        )
        return None


async def cancel_inflight_refresh() -> None:
    """取消并等待在途后台刷新任务（应用关停时须早于出站客户端关闭调用）。"""
    global _inflight
    task = _inflight
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception as exc:  # noqa: BLE001 关停阶段只告警，不打断后续释放
        logger.warning("等待在途 CTI 目录刷新结束时异常：{}", type(exc).__name__)
    finally:
        if _inflight is task:
            _inflight = None


async def _refresh_in_background() -> None:
    """后台刷新任务体：执行一轮刷新并清空在途标记（取消除外自吞异常）。"""
    global _inflight
    try:
        await refresh_catalog()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 后台任务不绑请求生命周期，异常自行吞掉并告警
        logger.warning("CTI 目录后台刷新异常：{}", type(exc).__name__)
    finally:
        if _inflight is asyncio.current_task():
            _inflight = None


def _refresh_due(snapshot: CtiCatalogSnapshot | None, now_mono: float) -> bool:
    """判断是否到达刷新节拍：无快照或节拍 ``<=0`` 视为到期。"""
    if snapshot is None:
        return True
    interval = float(settings.CTI_CATALOG_REFRESH_SECONDS)
    if interval <= 0:
        return True
    return (now_mono - snapshot.fetched_mono) >= interval


def _parse_catalog_payload(body: Any) -> tuple[CtiCatalogEntry, ...]:
    """按 T-18 严格校验接口 02 响应并构造目录条目。

    校验失败只报字段路径与条目位置，不输出目录原值（T-16），允许并忽略额外字段。

    Args:
        body: ``gsi_contract.get_cti_catalog()`` 返回的 JSON 对象。

    Returns:
        tuple[CtiCatalogEntry, ...]: 已填好 ``embedding_text`` 的条目（顺序同响应）。

    Raises:
        _RefreshAttemptError: 任一必查项不满足（分类 ``t18_validation``，计入重试）。
    """
    if not isinstance(body, dict):
        raise _RefreshAttemptError("t18_validation", "响应体不是 JSON 对象")
    code = body.get("code")
    if isinstance(code, bool) or not isinstance(code, int) or code != _SUCCESS_CODE:
        raise _RefreshAttemptError("t18_validation", "外层 code 不是 200")
    data = body.get("data")
    if not isinstance(data, dict):
        raise _RefreshAttemptError("t18_validation", "data 不是对象")
    items = data.get("items")
    if not isinstance(items, list):
        raise _RefreshAttemptError("t18_validation", "data.items 缺失或不是数组")
    total = data.get("total")
    if isinstance(total, bool) or not isinstance(total, int):
        raise _RefreshAttemptError("t18_validation", "data.total 缺失或不是整数")
    if total != len(items):
        raise _RefreshAttemptError("t18_validation", "data.total 与 items 数量不一致")

    entries: list[CtiCatalogEntry] = []
    seen_info_ids: set[str] = set()
    for index, item in enumerate(items):
        prefix = f"items[{index}]"
        if not isinstance(item, dict):
            raise _RefreshAttemptError("t18_validation", f"{prefix} 不是对象")
        values: dict[str, str] = {}
        for field in CATALOG_FIELDS:
            if field not in item:
                raise _RefreshAttemptError("t18_validation", f"{prefix}.{field} 缺失")
            value = item[field]
            if not isinstance(value, str):
                raise _RefreshAttemptError("t18_validation", f"{prefix}.{field} 不是字符串")
            values[field] = value
        if not values["info_id"].strip():
            raise _RefreshAttemptError("t18_validation", f"{prefix}.info_id 为空白")
        if not values["cti"].strip():
            raise _RefreshAttemptError("t18_validation", f"{prefix}.cti 为空白")
        if values["info_id"] in seen_info_ids:
            raise _RefreshAttemptError("t18_validation", f"{prefix}.info_id 重复")
        seen_info_ids.add(values["info_id"])
        raw_entry = CtiCatalogEntry(**values)
        entries.append(replace(raw_entry, embedding_text=build_entry_text(raw_entry)))
    return tuple(entries)


async def _embed_entries(entries: tuple[CtiCatalogEntry, ...]) -> tuple[tuple[float, ...], ...]:
    """用默认嵌入模型批量向量化条目文本，并校验返回条数与维度一致。

    Args:
        entries: 已拼装 ``embedding_text`` 的非空目录条目。

    Returns:
        tuple[tuple[float, ...], ...]: 与条目同序的 float32 只读向量矩阵。

    Raises:
        _RefreshAttemptError: 嵌入客户端不可用、调用失败、返回条数或维度不一致。
    """
    texts = [entry.embedding_text for entry in entries]
    try:
        raw_vectors = await get_embedding_client().embed_texts(texts)
    except Exception as exc:  # noqa: BLE001 目录刷新统一按读取失败处理
        raise _RefreshAttemptError("embedding_error", type(exc).__name__) from exc
    try:
        count = len(raw_vectors)
    except TypeError as exc:
        raise _RefreshAttemptError("vector_shape_invalid", type(exc).__name__) from exc
    if count != len(entries):
        raise _RefreshAttemptError(
            "vector_count_mismatch",
            f"向量条数与条目数不一致：entries={len(entries)} vectors={count}",
        )
    try:
        vectors = tuple(_freeze_vector(vector) for vector in raw_vectors)
    except (TypeError, ValueError) as exc:
        raise _RefreshAttemptError("vector_shape_invalid", type(exc).__name__) from exc
    dims = {len(vector) for vector in vectors}
    if 0 in dims or len(dims) != 1:
        raise _RefreshAttemptError("vector_dimension_mismatch", "向量维度不一致或为空")
    return vectors


def _freeze_vector(vector: Sequence[float]) -> tuple[float, ...]:
    """把单条向量量化到 float32 并冻结成只读元组。"""
    return tuple(float(value) for value in array("f", vector))
