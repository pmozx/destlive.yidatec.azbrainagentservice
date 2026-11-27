"""聊天模型调用面（``app.core.clients.llm``）的构造回归测试。

守住两条：① 构造参数按「档案参数 + 单次覆盖」合并，且缓存键把这些参数算进去——换参数
不能复用实例；② 本地部署的 provider 写法归一成 OpenAI 兼容协议，否则 vLLM / llama.cpp
会报 ``Unsupported provider``。

调用与解析的用例在 ``tests/modules/kb/test_chat_generation.py``：出口已经搬到生成接缝上，
这里只留「按档案取实例」这一件事。不触达真实模型服务：桩替换 ``init_chat_model`` 的返回值。
"""

from dataclasses import replace
from typing import Any

import pytest

from app.config.setting import settings
from app.core.agents import PURPOSE_KB_ANSWER, ModelProfile, build_profile
from app.core.agents import model_builder as builder_module
from app.core.agents.model_builder import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    ChatModelBuilder,
    chat_provider,
)
from app.core.clients.llm import LlmClient

MODEL = "stub-model"
BASE_URL = "http://127.0.0.1:9"


def _profile() -> ModelProfile:
    """一份直接构造的档案：本文件只验客户端，不查配置表（ADR-0009 后也没有 env 可拼）。"""
    return build_profile(PURPOSE_KB_ANSWER, key=MODEL, model=MODEL, base_url=BASE_URL)


async def test_chat_model_merges_profile_params_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """构造参数 = 档案参数 + 单次覆盖；缓存按「模型 + 端点 + 密钥 + 全部参数」分桶。

    同参数复用实例（省一次 SDK 构造），覆盖参数则是另一份请求配置——复用会让前一次
    调用静默改掉后一次的设定。
    """
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_init(model: str, **kwargs: Any) -> object:
        calls.append((model, dict(kwargs)))
        return object()

    monkeypatch.setattr(builder_module, "init_chat_model", fake_init)
    client = LlmClient(builder=ChatModelBuilder())
    profile = _profile()

    first = client.chat_model(profile)
    assert client.chat_model(profile) is first, "同档案同参数必须复用实例"
    assert len(calls) == 1

    model, kwargs = calls[0]
    assert model == MODEL
    assert kwargs["model_provider"] == "openai"
    assert kwargs["base_url"] == BASE_URL
    assert kwargs["streaming"] is True and kwargs["stream_usage"] is True
    assert kwargs["temperature"] == settings.KB_ANSWER_TEMPERATURE
    assert kwargs["max_tokens"] == settings.KB_ANSWER_MAX_TOKENS
    assert kwargs["timeout"] == DEFAULT_TIMEOUT_SECONDS, "行里没配 timeout 时用构造层内置保底"
    assert kwargs["max_retries"] == DEFAULT_MAX_RETRIES

    overridden = client.chat_model(profile, overrides={"max_tokens": 100})
    assert overridden is not first, "覆盖参数是另一份请求配置，不能复用实例"
    assert calls[1][1]["max_tokens"] == 100
    assert calls[1][1]["temperature"] == settings.KB_ANSWER_TEMPERATURE, "覆盖只能改自己声明的键"

    await client.aclose()


async def test_local_provider_is_normalized_to_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    """本地部署（vLLM / TEI / llama.cpp）走 OpenAI 兼容协议：provider 透传会报 Unsupported provider。"""
    calls: list[dict[str, Any]] = []

    def fake_init(model: str, **kwargs: Any) -> object:
        calls.append(dict(kwargs))
        return object()

    monkeypatch.setattr(builder_module, "init_chat_model", fake_init)
    client = LlmClient(builder=ChatModelBuilder())
    # 档案里的 provider 是配置表给的：这里直接换成页面会让人填的本地写法
    local = replace(_profile(), provider="vllm")

    assert chat_provider("local") == "openai"
    assert chat_provider("") == "openai"
    assert chat_provider("ollama") == "ollama", "Ollama 协议不同，不能被归一"

    local_model = client.chat_model(local)
    assert calls[0]["model_provider"] == "openai"
    assert client.chat_model(_profile()) is local_model, "归一后与 openai 写法同缓存键"

    await client.aclose()
