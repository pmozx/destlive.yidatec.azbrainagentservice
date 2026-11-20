"""模型运行时（``app.core.agents.model_runtime``）的回归测试。

运行时是「配置行 → 可用模型」的装配段，本文件守住四条：

1. **装配报告**：可用键、失败清单、默认键与装配时间一次摊开，启动日志据此留痕；
2. **单行失败隔离**：配置表是运维手填的，一行写错只跳过该行，同批其它行照常可用；
3. **默认键只指向真正建成的模型**：默认行自身失败时退到第一条可用行；
4. **判死的行不再重试**：由配置行投影的档案取用时直接给可读的 503 原因；管理侧连通性
   测试（``from_config=False``）不受此约束——它就是要真的试一次才知道通不通。

构造层与取数动作都是注入的替身，不触达数据库与厂商服务。
"""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import status

from app.core.agents.model_builder import ModelDefaults
from app.core.agents.model_runtime import ModelRuntime
from app.core.agents.profiles import PURPOSE_KB_ANSWER, ModelProfile
from app.core.agents.registry import ModelConfigRow
from app.core.exceptions import CustomException

_DEFAULTS = ModelDefaults(base_url="http://gateway.local/v1", api_key="sk-env", timeout=30.0, max_retries=2)


def _row(**overrides: Any) -> ModelConfigRow:
    """一行对话模型配置（只带运行时装配会读到的列）。"""
    base: dict[str, Any] = {
        "key": "deepseek-flash",
        "name": "DeepSeek 快速档",
        "model_type": "chat",
        "model_name": "deepseek-ai/DeepSeek-V4-Flash",
        "provider": "openai",
        "base_url": "http://gateway.local/v1",
        "api_key": "sk-row",
        "defaults": {"temperature": 0.7},
        "is_default": False,
    }
    base.update(overrides)
    return ModelConfigRow(**base)


class _FakeBuilder:
    """替身构造层：``fail`` 里的键抛错，其余返回带键的实例并记录收到的档案。"""

    def __init__(self, fail: frozenset[str] = frozenset()) -> None:
        self._fail = fail
        self.profiles: list[ModelProfile] = []
        self.closed = 0

    def build(
        self,
        profile: ModelProfile,
        *,
        defaults: ModelDefaults | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> SimpleNamespace:
        self.profiles.append(profile)
        if profile.key in self._fail:
            raise ConnectionError("dial tcp 10.0.0.7:4000: connect: connection refused")
        return SimpleNamespace(key=profile.key, model=profile.model, params=dict(profile.params))

    async def aclose(self) -> None:
        self.closed += 1


def _runtime(rows: list[ModelConfigRow], builder: _FakeBuilder | None = None) -> ModelRuntime:
    """装一份运行时：取数直接返回 ``rows``（不经过注册表与数据库）。"""

    async def rows_provider() -> list[ModelConfigRow]:
        return list(rows)

    return ModelRuntime(builder=builder or _FakeBuilder(), rows_provider=rows_provider)


def _profile(key: str, *, from_config: bool = True) -> ModelProfile:
    """取用侧档案：默认按业务取用路径（受装配期判死约束）。"""
    return ModelProfile(purpose=PURPOSE_KB_ANSWER, key=key, model=key, from_config=from_config)


async def test_report_lists_usable_models_and_default() -> None:
    """装配报告要摊开三件事：哪些建成、哪个是默认、有没有失败。"""
    builder = _FakeBuilder()
    runtime = _runtime(
        [_row(key="fast"), _row(key="strong", is_default=True, model_name="deepseek-ai/DeepSeek-V4-Pro")],
        builder,
    )

    report = await runtime.ensure_loaded()

    assert report.model_keys == ("fast", "strong")
    assert report.default_key == "strong"
    assert report.failures == {}
    assert report.loaded_at is not None
    assert [profile.model for profile in builder.profiles] == [
        "deepseek-ai/DeepSeek-V4-Flash",
        "deepseek-ai/DeepSeek-V4-Pro",
    ], "体检用的是行自己的模型名，不是标识"


async def test_single_row_failure_does_not_starve_the_batch() -> None:
    """一行写错只跳过该行：其余模型照常可用，失败原因进报告。"""
    runtime = _runtime(
        [_row(key="broken", base_url="http://10.0.0.7:4000/v1"), _row(key="fast")],
        _FakeBuilder(fail=frozenset({"broken"})),
    )

    report = await runtime.ensure_loaded()

    assert report.model_keys == ("fast",)
    assert list(report.failures) == ["broken"]
    assert "connect" in report.failures["broken"], "报告里要留原始失败原因"


async def test_default_key_falls_back_when_the_default_row_fails() -> None:
    """默认行自己建不成时，默认键必须退到真正可用的那一行（不能指向不存在的模型）。"""
    runtime = _runtime(
        [_row(key="strong", is_default=True), _row(key="fast")],
        _FakeBuilder(fail=frozenset({"strong"})),
    )

    report = await runtime.ensure_loaded()

    assert report.default_key == "fast"


async def test_unchanged_rows_reuse_the_snapshot() -> None:
    """行内容没变就不重复构造：装配是启动期体检，不该每轮问答都重建一遍。"""
    builder = _FakeBuilder()
    runtime = _runtime([_row()], builder)

    await runtime.ensure_loaded()
    await runtime.ensure_loaded()
    assert len(builder.profiles) == 1

    runtime.invalidate()
    await runtime.ensure_loaded()
    assert len(builder.profiles) == 2, "过期标记后必须重建一次"


async def test_dead_row_reports_reason_instead_of_retrying() -> None:
    """装配期已判死的行：取用直接给 503 与原始原因，不再向上游发一次注定失败的请求。"""
    runtime = _runtime([_row(key="broken")], _FakeBuilder(fail=frozenset({"broken"})))
    await runtime.ensure_loaded()

    with pytest.raises(CustomException) as dead:
        runtime.model_for(_profile("broken"), defaults=_DEFAULTS)

    assert dead.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "装配期初始化失败" in dead.value.msg
    assert "connect" in dead.value.msg


async def test_verdict_only_constrains_profiles_projected_from_config() -> None:
    """判死只约束业务取用路径的档案：管理侧连通性测试要真的试一次。"""
    builder = _FakeBuilder(fail=frozenset({"broken"}))
    runtime = _runtime([_row(key="broken")], builder)
    await runtime.ensure_loaded()

    with pytest.raises(CustomException) as dead:
        runtime.model_for(_profile("broken"), defaults=_DEFAULTS)
    assert dead.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert len(builder.profiles) == 1, "判死的行不该再构造一次"

    # 连通性测试的档案不带标记：照常走构造层，抛的是原始错误（不是「装配期已判死」）
    with pytest.raises(ConnectionError):
        runtime.model_for(_profile("broken", from_config=False), defaults=_DEFAULTS)
    assert builder.profiles[-1].key == "broken", "不带标记的档案要真的走到构造层"


async def test_aclose_releases_the_construction_layer() -> None:
    """关停要收掉构造层的连接池：运行时是它唯一的生命周期持有者。"""
    builder = _FakeBuilder()
    runtime = _runtime([_row()], builder)

    await runtime.aclose()

    assert builder.closed == 1
