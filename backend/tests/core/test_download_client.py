"""下载客户端：读超时取当前配置，而不是进程级客户端建池时的快照。"""

import httpx

from app.config.setting import settings
from app.core.clients import download as download_module


class _Response:
    """最小响应桩：状态码、头与分片字节流。"""

    def __init__(self, parts: list[bytes]) -> None:
        self.status_code = httpx.codes.OK
        self.headers: dict[str, str] = {}
        self._parts = parts

    async def aiter_bytes(self):
        for part in self._parts:
            yield part


class _Stream:
    """最小流式上下文桩：只回放一份响应。"""

    def __init__(self, response: _Response) -> None:
        self._response = response

    async def __aenter__(self) -> _Response:
        return self._response

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class _Client:
    """记录每次调用实际生效的超时。"""

    def __init__(self, parts: list[bytes]) -> None:
        self._parts = parts
        self.timeouts: list[float | None] = []

    def stream(self, method: str, url: str, *, timeout: float | None = None) -> _Stream:
        self.timeouts.append(timeout)
        return _Stream(_Response(self._parts))


async def test_download_bytes_reads_timeout_from_settings(monkeypatch) -> None:
    """未显式传 timeout 时每次调用都取配置值：改配置不需要重建进程级客户端。"""
    client = _Client([b"ok"])
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    monkeypatch.setattr(settings, "DOWNLOAD_TIMEOUT_SECONDS", 12.5)

    content = await download_module.download_bytes("http://example.com/a.md", max_bytes=1024)

    assert content == b"ok"
    assert client.timeouts == [12.5]


async def test_download_bytes_keeps_explicit_timeout(monkeypatch) -> None:
    """显式传入的 timeout 优先：调用方临时调整不该被配置覆盖。"""
    client = _Client([b"ok"])
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    monkeypatch.setattr(settings, "DOWNLOAD_TIMEOUT_SECONDS", 12.5)

    await download_module.download_bytes("http://example.com/a.md", max_bytes=1024, timeout=3.0)

    assert client.timeouts == [3.0]
