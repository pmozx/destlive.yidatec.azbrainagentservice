"""预测 03 配置快照进程内缓存单测：命中、LRU 淘汰、并发单飞、失败不覆盖与环境指纹隔离。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest

from app.config.setting import settings
from app.modules.predict.dec import config_cache
from tests.modules.predict.dec_support import CONFIG_VERSION, OTHER_CONFIG_VERSION, snapshot

_THIRD_VERSION = "c" * 64
_ENV_A = "https://a.example.com/gsi-api"
_ENV_B = "https://b.example.com/gsi-api"


@pytest.fixture(autouse=True)
def _cache_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """每个用例独占空缓存，并把出站环境指纹钉在固定值。"""
    config_cache.reset_dec_config_cache()
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", _ENV_A)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    monkeypatch.setattr(settings, "DEC_CONFIG_CACHE_MAX_ENTRIES", 32)
    yield
    config_cache.reset_dec_config_cache()


async def test_cache_hit_skips_loader() -> None:
    """同版本二次读取直接命中缓存，不再调用 loader。"""
    snap = snapshot()
    calls: list[str] = []

    async def loader():
        calls.append("load")
        return snap

    first = await config_cache.get_or_load(CONFIG_VERSION, loader)
    second = await config_cache.get_or_load(CONFIG_VERSION, loader)

    assert first is snap
    assert second is snap
    assert calls == ["load"]


async def test_cache_lru_evicts_least_recently_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """容量为 2 时：命中刷新位置，新写入淘汰最久未用的版本。"""
    monkeypatch.setattr(settings, "DEC_CONFIG_CACHE_MAX_ENTRIES", 2)
    snaps = {"v1": snapshot(), "v2": snapshot(), "v3": snapshot()}
    loads = {"v1": 0, "v2": 0, "v3": 0}
    versions = {"v1": CONFIG_VERSION, "v2": OTHER_CONFIG_VERSION, "v3": _THIRD_VERSION}

    async def load_version(name: str):
        loads[name] += 1
        return snaps[name]

    await config_cache.get_or_load(versions["v1"], lambda: load_version("v1"))
    await config_cache.get_or_load(versions["v2"], lambda: load_version("v2"))
    # 命中 v1 使其成为最近使用；随后写入 v3 时应淘汰 v2
    await config_cache.get_or_load(versions["v1"], lambda: load_version("v1"))
    await config_cache.get_or_load(versions["v3"], lambda: load_version("v3"))
    assert loads == {"v1": 1, "v2": 1, "v3": 1}

    # v2 已被淘汰，需要重新加载；此时写入 v2 淘汰 v1
    await config_cache.get_or_load(versions["v2"], lambda: load_version("v2"))
    assert loads == {"v1": 1, "v2": 2, "v3": 1}
    # 刚使用过的 v2 命中缓存，不重新加载
    await config_cache.get_or_load(versions["v2"], lambda: load_version("v2"))
    assert loads == {"v1": 1, "v2": 2, "v3": 1}
    # 写入 v1：淘汰此时最久未用的 v3
    await config_cache.get_or_load(versions["v1"], lambda: load_version("v1"))
    assert loads == {"v1": 2, "v2": 2, "v3": 1}
    # v3 已被淘汰，重新加载一次；此时淘汰 v2
    await config_cache.get_or_load(versions["v3"], lambda: load_version("v3"))
    assert loads == {"v1": 2, "v2": 2, "v3": 2}


async def test_cache_concurrent_misses_single_flight() -> None:
    """同版本并发未命中只发起一次 loader，全部请求拿到同一个快照对象。"""
    snap = snapshot()
    calls = 0

    async def slow_loader():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        return snap

    results = await asyncio.gather(
        *(config_cache.get_or_load(CONFIG_VERSION, slow_loader) for _ in range(5))
    )

    assert calls == 1
    assert all(result is snap for result in results)


async def test_cache_does_not_store_loader_failure() -> None:
    """loader 失败不写缓存：失败两次后第三次成功，之后再次命中缓存。"""
    snap = snapshot()
    attempts = 0

    async def flaky_loader():
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise RuntimeError("上游暂不可用")
        return snap

    for _ in range(2):
        with pytest.raises(RuntimeError, match="上游暂不可用"):
            await config_cache.get_or_load(CONFIG_VERSION, flaky_loader)
    assert attempts == 2

    loaded = await config_cache.get_or_load(CONFIG_VERSION, flaky_loader)
    assert loaded is snap
    assert attempts == 3

    cached = await config_cache.get_or_load(CONFIG_VERSION, flaky_loader)
    assert cached is snap
    assert attempts == 3


async def test_cache_key_includes_env_fingerprint_and_keeps_old_snapshot_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """切换出站环境不串用快照；新环境加载失败不覆盖原环境已缓存的旧快照。"""
    snap_a = snapshot()
    snap_b = snapshot()
    loads_a = 0
    loads_b = 0

    async def loader_a():
        nonlocal loads_a
        loads_a += 1
        return snap_a

    async def loader_b():
        nonlocal loads_b
        loads_b += 1
        return snap_b

    first = await config_cache.get_or_load(CONFIG_VERSION, loader_a)
    assert first is snap_a
    assert loads_a == 1

    # 环境指纹去空白：仅首尾空白差异仍命中同一缓存
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", f" {_ENV_A} ")
    assert await config_cache.get_or_load(CONFIG_VERSION, loader_a) is snap_a
    assert loads_a == 1

    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", _ENV_B)

    # 环境 B 首次加载失败：不写缓存，也不影响环境 A 已缓存的旧快照
    async def failing_loader_b():
        nonlocal loads_b
        loads_b += 1
        raise RuntimeError("环境 B 暂不可用")

    with pytest.raises(RuntimeError):
        await config_cache.get_or_load(CONFIG_VERSION, failing_loader_b)
    assert loads_b == 1

    # 环境 B 重试成功并写入，之后命中缓存
    assert await config_cache.get_or_load(CONFIG_VERSION, loader_b) is snap_b
    assert loads_b == 2
    assert await config_cache.get_or_load(CONFIG_VERSION, failing_loader_b) is snap_b
    assert loads_b == 2

    # 切回环境 A：原快照 A 仍在，无需重新加载
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", _ENV_A)

    async def unexpected_loader():
        raise AssertionError("环境 A 的快照应仍命中缓存")

    assert await config_cache.get_or_load(CONFIG_VERSION, unexpected_loader) is snap_a
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", _ENV_B)
    assert await config_cache.get_or_load(CONFIG_VERSION, unexpected_loader) is snap_b


async def test_cache_key_includes_path_rewrite_prefixes(monkeypatch: pytest.MonkeyPatch) -> None:
    """签名路径重写前后缀参与环境指纹：改写前缀后同版本需重新加载。"""
    snap = snapshot()
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return snap

    assert await config_cache.get_or_load(CONFIG_VERSION, loader) is snap
    assert calls == 1

    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "/gsi-api")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "/gsi-test-api")
    assert await config_cache.get_or_load(CONFIG_VERSION, loader) is snap
    assert calls == 2

    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "/gsi-uat-api")
    assert await config_cache.get_or_load(CONFIG_VERSION, loader) is snap
    assert calls == 3


async def test_reset_cache_clears_snapshots_and_locks() -> None:
    """``reset_dec_config_cache`` 清空缓存，重置后同版本重新调用 loader。"""
    snap = snapshot()
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return snap

    await config_cache.get_or_load(CONFIG_VERSION, loader)
    config_cache.reset_dec_config_cache()
    await config_cache.get_or_load(CONFIG_VERSION, loader)

    assert calls == 2
