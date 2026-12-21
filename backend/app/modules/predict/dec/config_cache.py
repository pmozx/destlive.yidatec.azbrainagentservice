"""预测 03 配置快照进程内缓存：环境指纹 + 版本为键、无 TTL、LRU 淘汰、异步锁单飞。

键取 ``(GSI_CONTRACT_BASE_URL, 签名路径重写来源, 重写目标, config_version)``，避免切换
出站环境时串用快照；同版本快照按契约不可变，所以不设 TTL 刷新。失败（出站异常或结构
非法）不写缓存、不覆盖已有的旧成功快照；并发请求同版本时在 ``asyncio.Lock`` 内双检，
只发起一次出站。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from app.config.setting import settings

from .observability import record_cache_hit
from .schema import DecConfigSnapshot

#: 缓存键：环境指纹三元组 + 配置版本
ConfigCacheKey = tuple[str, str, str, str]

_CONFIG_CACHE: OrderedDict[ConfigCacheKey, DecConfigSnapshot] = OrderedDict()
_LOCKS: dict[ConfigCacheKey, asyncio.Lock] = {}
#: 进程内 03 缓存命中 / 未命中计数（运维观测口径，随 reset 一起清零）
_HIT_COUNT = 0
_MISS_COUNT = 0


def _mark_hit() -> None:
    """记一次缓存命中：进程计数器加一，并写入当前请求观测。"""
    global _HIT_COUNT
    _HIT_COUNT += 1
    record_cache_hit(True)


def _mark_miss() -> None:
    """记一次缓存未命中（回源加载）：进程计数器加一，并写入当前请求观测。"""
    global _MISS_COUNT
    _MISS_COUNT += 1
    record_cache_hit(False)


def _cache_key(config_version: str) -> ConfigCacheKey:
    """按当前出站环境配置与版本拼缓存键。"""
    return (
        settings.GSI_CONTRACT_BASE_URL.strip(),
        settings.GSI_CONTRACT_SIGN_PATH_REWRITE_FROM.strip(),
        settings.GSI_CONTRACT_SIGN_PATH_REWRITE_TO.strip(),
        config_version,
    )


def _max_entries() -> int:
    """缓存容量上限（至少 1 条，避免被配成 0 导致永远无法命中）。"""
    return max(1, int(settings.DEC_CONFIG_CACHE_MAX_ENTRIES))


def _store(key: ConfigCacheKey, snapshot: DecConfigSnapshot) -> None:
    """写入快照并执行 LRU 淘汰（最近使用的保留，最久未用的先出，同时回收空闲锁）。

    Args:
        key: 缓存键（环境指纹三元组 + 配置版本）。
        snapshot: 解析后的配置快照。
    """
    _CONFIG_CACHE[key] = snapshot
    _CONFIG_CACHE.move_to_end(key)
    limit = _max_entries()
    while len(_CONFIG_CACHE) > limit:
        evicted, _ = _CONFIG_CACHE.popitem(last=False)
        lock = _LOCKS.get(evicted)
        if lock is not None and not lock.locked():
            _LOCKS.pop(evicted, None)


async def get_or_load(
    config_version: str,
    loader: Callable[[], Awaitable[DecConfigSnapshot]],
) -> DecConfigSnapshot:
    """取 03 配置快照：命中缓存直接返回，未命中经单飞锁调用 loader 并写缓存。

    同一版本的并发未命中请求共享一次出站：先拿到锁的请求执行 loader，其余请求在锁内
    二次检查缓存后直接命中；loader 失败不写缓存，也不覆盖已有快照，异常照常上抛。

    Args:
        config_version: 配置版本（64 位小写十六进制），参与缓存键。
        loader: 缓存未命中时的异步加载函数（内部完成 03 出站与结构校验）。

    Returns:
        DecConfigSnapshot: 解析后的不可变配置快照。
    """
    key = _cache_key(config_version)
    cached = _CONFIG_CACHE.get(key)
    if cached is not None:
        _CONFIG_CACHE.move_to_end(key)
        _mark_hit()
        return cached

    lock = _LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        cached = _CONFIG_CACHE.get(key)
        if cached is not None:
            _CONFIG_CACHE.move_to_end(key)
            _mark_hit()
            return cached
        _mark_miss()
        snapshot = await loader()
        _store(key, snapshot)
        return snapshot


def cache_counts() -> dict[str, int]:
    """返回进程内 03 缓存命中 / 未命中累计计数（键为 ``hit`` / ``miss``）。"""
    return {"hit": _HIT_COUNT, "miss": _MISS_COUNT}


def reset_dec_config_cache() -> None:
    """清空配置快照缓存、单飞锁与命中计数（单测隔离与运行期重置用）。"""
    global _HIT_COUNT, _MISS_COUNT
    _CONFIG_CACHE.clear()
    _LOCKS.clear()
    _HIT_COUNT = 0
    _MISS_COUNT = 0
