"""模型运行时（``app.core.agents.model_runtime``）的回归测试。

运行时是「配置行 → 可用模型」的装配段，本文件守住五条：

1. **装配报告**：可用键、失败清单、默认键、缺默认行的服务类型与装配时间一次摊开；
2. **单行失败隔离**：配置表是运维手填的，一行写错只跳过该行，同批其它行照常可用；
3. **默认键只指向真正建成的模型**：默认行自身失败时退到第一条可用行；
4. **判死的行不再重试**：取用时直接给可读的 503 原因；管理侧连通性测试
   （``check_verdict=False``）不受此约束——它就是要真的试一次才知道通不通；
5. **嵌入 / 重排序 / 语音识别也判死**：默认行缺 ``base_url`` 进失败清单，缺默认行的类型进
   ``missing_defaults``（ADR-0009：这几类没有 env 兜底）。

构造层与取数动作都是注入的替身，不触达数据库与厂商服务。
"""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import status

from app.core.agents.model_runtime import ModelRuntime
from app.core.agents.profiles import PURPOSE_KB_ANSWER, ModelProfile
from app.core.agents.registry import ModelConfigRow
from app.core.exceptions import CustomException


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


def _service_row(**overrides: Any) -> ModelConfigRow:
    """一行嵌入 / 重排序默认行（装配体检只做静态判定，不构造实例）。"""
    base: dict[str, Any] = {
        "key": "bge-m3-local",
        "name": "bge-m3",
        "model_type": "embedding",
        "model_name": "bge-m3",
        "provider": "ollama",
        "base_url": "http://service-brain-ollama:11434",
        "api_key": "",
        "defaults": {},
        "is_default": True,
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
        overrides: dict[str, Any] | None = None,
    ) -> SimpleNamespace:
        self.profiles.append(profile)
        if profile.key in self._fail:
            raise ConnectionError("dial tcp 10.0.0.7:4000: connect: connection refused")
        return SimpleNamespace(key=profile.key, model=profile.model, params=dict(profile.params))

    async def aclose(self) -> None:
        self.closed += 1


def _runtime(
    rows: list[ModelConfigRow],
    builder: _FakeBuilder | None = None,
    service_rows: list[ModelConfigRow] | None = None,
) -> ModelRuntime:
    """装一份运行时：取数直接返回值（不经过注册表与数据库）。"""

    async def rows_provider() -> list[ModelConfigRow]:
        return list(rows)

    async def service_rows_provider() -> list[ModelConfigRow]:
        return list(service_rows or [])

    return ModelRuntime(
        builder=builder or _FakeBuilder(),
        rows_provider=rows_provider,
        service_rows_provider=service_rows_provider,
    )


def _profile(key: str) -> ModelProfile:
    """业务取用路径的档案（受装配期判死约束）。"""
    return ModelProfile(purpose=PURPOSE_KB_ANSWER, key=key, model=key)


async def test_report_lists_usable_models_and_default() -> None:
    """装配报告要摊开三件事：哪些建成、哪个是默认、有没有失败。"""
    builder = _FakeBuilder()
    runtime = _runtime(
        [_row(key="fast"), _row(key="strong", is_default=True, model_name="deepseek-ai/DeepSeek-V4-Pro")],
        builder,
        service_rows=[
            _service_row(),
            _service_row(
                key="bge-reranker",
                name="bge-reranker",
                model_type="rerank",
                provider="openai",
                base_url="http://service-brain-rerank:8001",
            ),
            _service_row(
                key="xingchen-asr",
                name="XingChen ASR",
                model_type="asr",
                provider="openai",
                base_url="https://api.siliconflow.cn/v1",
            ),
        ],
    )

    report = await runtime.ensure_loaded()

    assert report.model_keys == ("fast", "strong")
    assert report.default_key == "strong"
    assert report.failures == {}
    assert report.missing_defaults == ()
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
        runtime.model_for(_profile("broken"))

    assert dead.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "装配期初始化失败" in dead.value.msg
    assert "connect" in dead.value.msg


async def test_connectivity_test_bypasses_the_verdict() -> None:
    """管理侧连通性测试传 ``check_verdict=False``：判死的行也要真的试一次。"""
    builder = _FakeBuilder(fail=frozenset({"broken"}))
    runtime = _runtime([_row(key="broken")], builder)
    await runtime.ensure_loaded()

    with pytest.raises(ConnectionError):
        runtime.model_for(_profile("broken"), check_verdict=False)
    assert builder.profiles[-1].key == "broken", "关掉判死后要真的走到构造层"


async def test_service_default_rows_are_checked_statically() -> None:
    """嵌入 / 重排序默认行只做静态体检：地址为空进失败清单，缺默认行的类型单独列出。"""
    runtime = _runtime(
        [],
        service_rows=[_service_row(base_url="", key="bge-m3-local")],
    )

    report = await runtime.ensure_loaded()

    assert "bge-m3-local" in report.failures
    assert "base_url" in report.failures["bge-m3-local"]
    assert report.missing_defaults == ("rerank", "asr"), "没有默认行的类型要单独列出"


async def test_service_rows_with_address_pass_the_check() -> None:
    """三类默认行都填了地址时：不进失败清单，也不进缺默认行清单。"""
    runtime = _runtime(
        [],
        service_rows=[
            _service_row(),
            _service_row(key="bge-reranker-v2-m3", model_type="rerank", provider="local", base_url="http://rerank:8001"),
            _service_row(
                key="xingchen-asr",
                model_type="asr",
                provider="openai",
                base_url="https://api.siliconflow.cn/v1",
            ),
        ],
    )

    report = await runtime.ensure_loaded()

    assert report.failures == {}
    assert report.missing_defaults == ()


async def test_asr_row_verdict_uses_service_label() -> None:
    """语音识别默认行缺地址时：失败文案用中文服务名，指向配置行。"""
    runtime = _runtime([], service_rows=[_service_row(key="xingchen-asr", model_type="asr", base_url="")])

    report = await runtime.ensure_loaded()

    assert report.missing_defaults == ("embedding", "rerank")
    assert "语音识别服务 地址未配置" in report.failures["xingchen-asr"]


async def test_aclose_releases_the_construction_layer() -> None:
    """关停要收掉构造层的连接池：运行时是它唯一的生命周期持有者。"""
    builder = _FakeBuilder()
    runtime = _runtime([_row()], builder)

    await runtime.aclose()

    assert builder.closed == 1
