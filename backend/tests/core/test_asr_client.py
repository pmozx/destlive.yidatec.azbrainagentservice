"""ASR 客户端单元测试：OpenAI 兼容请求形状、重试 / 解析 / 配置校验与工厂分派。"""

from pathlib import Path

import httpx
import pytest
from fastapi import status

from app.core.clients import asr as asr_module
from app.core.exceptions import CustomException

#: 单段主机名（容器服务名）不读代理环境变量，MockTransport 不会被环境代理绕开
ASR_BASE_URL = "http://asr-svc/v1"


def _client(
    handler,
    *,
    base_url: str = ASR_BASE_URL,
    api_key: str = "",
    model: str = "asr-model",
    max_retries: int | None = 0,
) -> asr_module.OpenAiCompatibleAsrClient:
    """构造注入 MockTransport 的 OpenAI 兼容 ASR 客户端（默认不重试，按用例覆盖）。"""
    return asr_module.OpenAiCompatibleAsrClient(
        base_url,
        api_key=api_key,
        model=model,
        max_retries=max_retries,
        transport=httpx.MockTransport(handler),
    )


def _capture_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """把 asr 模块里的退避等待替换成收集器，断言等待秒数且不做真实 sleep。"""
    sleeps: list[float] = []

    async def _record(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asr_module.asyncio, "sleep", _record)
    return sleeps


def test_asr_provider_normalizes_openai_compatible_aliases() -> None:
    """空值与 OpenAI 兼容别名统一归一成 openai；其他厂商名原样返回。"""
    for raw in ("", "  ", "openai", "OpenAI", "local", "vllm", "sglang", "xinference"):
        assert asr_module.asr_provider(raw) == "openai"
    for raw in ("llamacpp", "llama.cpp", "lmstudio", "openai_compatible", "openai-compatible"):
        assert asr_module.asr_provider(raw) == "openai"
    assert asr_module.asr_provider("azure") == "azure"
    assert asr_module.asr_provider(" Azure ") == "azure"


async def test_transcribe_posts_multipart_model_file_and_bearer() -> None:
    """multipart 含 model 与 file 字段、带 Bearer 头，响应原文进 AsrResult.raw。"""
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"text": "  你好  ", "duration": 3.2})

    client = _client(_handler, api_key="sk-test", model="asr-model")
    try:
        result = await client.transcribe(
            b"abc", filename="recording.mp3", content_type="audio/mpeg"
        )
    finally:
        await client.aclose()

    assert result.text == "  你好  "
    assert result.raw == {"text": "  你好  ", "duration": 3.2}
    assert len(requests) == 1
    sent = requests[0]
    assert sent.method == "POST"
    assert str(sent.url) == f"{ASR_BASE_URL}/audio/transcriptions"
    assert sent.headers["authorization"] == "Bearer sk-test"
    assert sent.headers["content-type"].startswith("multipart/form-data; boundary=")
    body = sent.content
    assert b'name="model"' in body
    assert b"asr-model" in body
    assert b'name="file"' in body
    assert b'filename="recording.mp3"' in body
    assert b"audio/mpeg" in body
    assert b"abc" in body


async def test_transcribe_derives_filename_content_type_from_audio_source(tmp_path: Path) -> None:
    """路径来源按文件名推导上传名与 Content-Type；字节来源无文件名时回落 audio.wav。"""
    calls: list[tuple[str, str, bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = request.content
        filename = "recording.wav" if b'filename="recording.wav"' in body else "audio.wav"
        calls.append((filename, request.headers["content-type"], body))
        return httpx.Response(200, json={"text": "ok"})

    audio_path = tmp_path / "recording.wav"
    audio_path.write_bytes(b"RIFF-demo-wav-bytes")
    client = _client(_handler, max_retries=0)
    try:
        from_path = await client.transcribe(audio_path)
        from_bytes = await client.transcribe(b"RIFF-bytes")
    finally:
        await client.aclose()

    assert from_path.text == "ok"
    assert from_bytes.text == "ok"
    assert len(calls) == 2
    path_name, path_body_type, path_body = calls[0]
    assert path_name == "recording.wav"
    assert path_body_type.startswith("multipart/form-data; boundary=")
    assert b"audio/wav" in path_body
    assert b"RIFF-demo-wav-bytes" in path_body
    bytes_name, _, bytes_body = calls[1]
    assert bytes_name == "audio.wav"
    assert b'filename="audio.wav"' in bytes_body
    assert b"audio/wav" in bytes_body
    assert b"RIFF-bytes" in bytes_body


async def test_transcribe_retries_retryable_status_then_succeeds(monkeypatch) -> None:
    """429 / 503 属于可重试失败：按指数退避重试后成功返回结果。"""
    sleeps = _capture_sleeps(monkeypatch)
    statuses = [429, 503, 200]
    attempts: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.content.count(b"asr-model"))
        code = statuses.pop(0)
        if code == 200:
            return httpx.Response(200, json={"text": "重试后成功"})
        return httpx.Response(code, text="temporary down")

    client = _client(_handler, max_retries=2)
    try:
        result = await client.transcribe(b"abc")
    finally:
        await client.aclose()

    assert result.text == "重试后成功"
    assert len(attempts) == 3
    assert sleeps == [0.5, 1.0]


async def test_transcribe_does_not_retry_non_retryable_4xx(monkeypatch) -> None:
    """400 等请求类错误立即失败，不重试、不带 status_code 以外的上下文。"""
    sleeps = _capture_sleeps(monkeypatch)
    attempts: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(400, text="invalid audio")

    client = _client(_handler, max_retries=2)
    try:
        with pytest.raises(asr_module.AsrError) as excinfo:
            await client.transcribe(b"abc")
    finally:
        await client.aclose()

    assert excinfo.value.status_code == 400
    assert "HTTP 400" in str(excinfo.value)
    assert "invalid audio" in str(excinfo.value)
    assert len(attempts) == 1
    assert sleeps == []


async def test_transcribe_exhausts_retries_and_raises_asr_error(monkeypatch) -> None:
    """可重试错误用尽重试预算后抛 AsrError，并带上最后一次 HTTP 状态码。"""
    sleeps = _capture_sleeps(monkeypatch)
    attempts: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503, text="still down")

    client = _client(_handler, max_retries=1)
    try:
        with pytest.raises(asr_module.AsrError) as excinfo:
            await client.transcribe(b"abc")
    finally:
        await client.aclose()

    assert excinfo.value.status_code == 503
    assert "HTTP 503" in str(excinfo.value)
    assert len(attempts) == 2
    assert sleeps == [0.5]


async def test_transcribe_retries_network_error_and_wraps(monkeypatch) -> None:
    """httpx 网络异常按可重试处理：用尽后抛 AsrError（无 HTTP 状态码）并保留异常类型。"""
    sleeps = _capture_sleeps(monkeypatch)
    attempts: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        raise httpx.ConnectError("connection refused")

    client = _client(_handler, max_retries=1)
    try:
        with pytest.raises(asr_module.AsrError) as excinfo:
            await client.transcribe(b"abc")
    finally:
        await client.aclose()

    assert excinfo.value.status_code is None
    assert "ConnectError" in str(excinfo.value)
    assert "connection refused" in str(excinfo.value)
    assert len(attempts) == 2
    assert sleeps == [0.5]


async def test_transcribe_rejects_non_json_and_invalid_payloads() -> None:
    """响应不是 JSON / 不是对象 / 缺字符串 text 都按结构异常抛 AsrError。"""
    queued: list[httpx.Response] = [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"foo": "bar"}),
        httpx.Response(200, json={"text": 123}),
    ]

    def _handler(request: httpx.Request) -> httpx.Response:
        return queued.pop(0)

    client = _client(_handler, max_retries=0)
    try:
        with pytest.raises(asr_module.AsrError) as non_json:
            await client.transcribe(b"abc")
        assert non_json.value.status_code == 200
        assert "非 JSON" in str(non_json.value)

        with pytest.raises(asr_module.AsrError) as not_object:
            await client.transcribe(b"abc")
        assert "期望 JSON 对象" in str(not_object.value)

        with pytest.raises(asr_module.AsrError) as missing_text:
            await client.transcribe(b"abc")
        assert "缺少字符串 text 字段" in str(missing_text.value)

        with pytest.raises(asr_module.AsrError) as wrong_type:
            await client.transcribe(b"abc")
        assert "缺少字符串 text 字段" in str(wrong_type.value)
    finally:
        await client.aclose()


async def test_transcribe_requires_base_url_and_model_with_503() -> None:
    """配置行缺地址或模型名时调用前就按 503 失败，不向上游发请求。"""
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"text": "unexpected"})

    missing_url = _client(_handler, base_url="   ")
    missing_model = _client(_handler, model="   ")
    try:
        with pytest.raises(CustomException) as url_exc:
            await missing_url.transcribe(b"abc")
        assert url_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "地址未配置" in url_exc.value.msg

        with pytest.raises(CustomException) as model_exc:
            await missing_model.transcribe(b"abc")
        assert model_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "模型名称未配置" in model_exc.value.msg
    finally:
        await missing_url.aclose()
        await missing_model.aclose()

    assert requests == []


async def test_create_asr_client_dispatches_openai_compatible_providers() -> None:
    """空值与本地 OpenAI 兼容 provider 都构造 OpenAI 兼容客户端，默认参数取内置保底值。"""
    for provider in ("", "openai", "OpenAI", "vllm", "local", "llama.cpp", "openai-compatible"):
        client = asr_module.create_asr_client(
            base_url=f"{ASR_BASE_URL}/",
            provider=provider,
            model="asr-model",
        )
        try:
            assert isinstance(client, asr_module.OpenAiCompatibleAsrClient)
            assert client.provider == "openai"
            assert client.base_url == ASR_BASE_URL
            assert client.endpoint == f"{ASR_BASE_URL}/audio/transcriptions"
            assert client.timeout == asr_module.DEFAULT_TIMEOUT_SECONDS
            assert client.max_retries == asr_module.DEFAULT_MAX_RETRIES
        finally:
            await client.aclose()


async def test_create_asr_client_passes_explicit_timeout_and_retries() -> None:
    """显式 timeout / max_retries 原样生效，负数重试次数收敛为 0。"""
    client = asr_module.create_asr_client(
        base_url=ASR_BASE_URL,
        provider="openai",
        api_key="sk-demo",
        model="asr-model",
        timeout=30.0,
        max_retries=0,
    )
    clamped = asr_module.create_asr_client(
        base_url=ASR_BASE_URL,
        model="asr-model",
        max_retries=-3,
    )
    try:
        assert client.timeout == 30.0
        assert client.max_retries == 0
        assert client.api_key == "sk-demo"
        assert clamped.max_retries == 0
    finally:
        await client.aclose()
        await clamped.aclose()


def test_create_asr_client_rejects_unknown_provider_with_503() -> None:
    """未适配的厂商名初始化即按 503 失败，并指明当前仅支持 OpenAI 兼容实现。"""
    with pytest.raises(CustomException) as excinfo:
        asr_module.create_asr_client(
            base_url=ASR_BASE_URL,
            provider="azure",
            model="asr-model",
        )

    assert excinfo.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "azure" in excinfo.value.msg
    assert "暂不支持的协议" in excinfo.value.msg


async def test_aclose_is_reusable_after_closing() -> None:
    """aclose 后再次调用不报错；下次调用重新建连接池仍可正常转写。"""

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "ok"})

    client = _client(_handler, max_retries=0)
    await client.aclose()
    await client.aclose()
    try:
        result = await client.transcribe(b"abc")
    finally:
        await client.aclose()

    assert result.text == "ok"

