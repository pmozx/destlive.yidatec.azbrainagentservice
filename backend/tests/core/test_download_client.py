"""下载客户端：读超时取当前配置，流式落盘 / 状态码 / 超限 / 残文件清理。"""

import httpx
import pytest

from app.config.setting import settings
from app.core.clients import download as download_module


class _Response:
    """最小响应桩：状态码、头与分片字节流（可选在流尾抛异常）。"""

    def __init__(
        self,
        parts: list[bytes],
        *,
        status_code: int = httpx.codes.OK,
        headers: dict[str, str] | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = dict(headers or {})
        self._parts = parts
        self._stream_error = stream_error

    async def aiter_bytes(self):
        for part in self._parts:
            yield part
        if self._stream_error is not None:
            raise self._stream_error


class _Stream:
    """最小流式上下文桩：只回放一份响应。"""

    def __init__(self, response: _Response) -> None:
        self._response = response

    async def __aenter__(self) -> _Response:
        return self._response

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class _Client:
    """记录每次调用实际生效的超时与地址，并按配置回放响应。"""

    def __init__(
        self,
        parts: list[bytes],
        *,
        status_code: int = httpx.codes.OK,
        headers: dict[str, str] | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self._parts = parts
        self._status_code = status_code
        self._headers = headers
        self._stream_error = stream_error
        self.timeouts: list[float | None] = []
        self.urls: list[str] = []

    def stream(self, method: str, url: str, *, timeout: float | None = None) -> _Stream:
        self.timeouts.append(timeout)
        self.urls.append(url)
        return _Stream(
            _Response(
                self._parts,
                status_code=self._status_code,
                headers=self._headers,
                stream_error=self._stream_error,
            )
        )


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


async def test_download_to_file_streams_chunks_to_disk_and_returns_info(monkeypatch, tmp_path) -> None:
    """流式分片写盘：返回实拉字节数与 Content-Type，超时默认取当前配置。"""
    client = _Client(
        [b"abc", b"def"],
        headers={"content-type": "audio/mpeg", "content-length": "6"},
    )
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    monkeypatch.setattr(settings, "DOWNLOAD_TIMEOUT_SECONDS", 9.5)
    dest = tmp_path / "recording.mp3"

    info = await download_module.download_to_file(
        "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
    )

    assert info == download_module.DownloadInfo(size_bytes=6, content_type="audio/mpeg")
    assert dest.read_bytes() == b"abcdef"
    assert client.timeouts == [9.5]
    assert client.urls == ["http://example.com/a.mp3"]


async def test_download_to_file_keeps_explicit_timeout(monkeypatch, tmp_path) -> None:
    """显式 timeout 优先于配置：单次调用可临时调整，不影响进程级客户端。"""
    client = _Client([b"ok"])
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    monkeypatch.setattr(settings, "DOWNLOAD_TIMEOUT_SECONDS", 12.5)

    await download_module.download_to_file(
        "http://example.com/a.mp3", max_bytes=1024, dest_path=tmp_path / "a.mp3", timeout=3.0
    )

    assert client.timeouts == [3.0]


async def test_download_to_file_reports_non_200_status_without_leaving_file(
    monkeypatch, tmp_path
) -> None:
    """非 200 把 HTTP 状态带在异常上（录音映射据此区分地址失效与来源故障），且不留文件。"""
    client = _Client([], status_code=404)
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    dest = tmp_path / "expired.mp3"

    with pytest.raises(download_module.DownloadError) as excinfo:
        await download_module.download_to_file(
            "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
        )

    assert excinfo.value.status_code == 404
    assert excinfo.value.too_large is False
    assert not dest.exists()


async def test_download_to_file_rejects_declared_length_over_limit(monkeypatch, tmp_path) -> None:
    """声明 Content-Length 超限时在写盘前就失败，不创建目标文件。"""
    client = _Client(
        [b"abc"], headers={"content-type": "audio/mpeg", "content-length": "2048"}
    )
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    dest = tmp_path / "big.mp3"

    with pytest.raises(download_module.DownloadError) as excinfo:
        await download_module.download_to_file(
            "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
        )

    assert excinfo.value.too_large is True
    assert excinfo.value.status_code is None
    assert not dest.exists()


async def test_download_to_file_rejects_actual_bytes_over_limit_and_cleans_partial(
    monkeypatch, tmp_path
) -> None:
    """实拉字节超限（声明缺失或偏小）立刻中断并删除写了一半的残文件。"""
    client = _Client([b"x" * 600, b"y" * 600], headers={"content-type": "audio/mpeg"})
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    dest = tmp_path / "big.mp3"

    with pytest.raises(download_module.DownloadError) as excinfo:
        await download_module.download_to_file(
            "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
        )

    assert excinfo.value.too_large is True
    assert not dest.exists()


async def test_download_to_file_maps_stream_error_and_removes_partial(monkeypatch, tmp_path) -> None:
    """流中网络错误归一为 DownloadError（无状态码），并清理已写入的残文件。"""
    client = _Client(
        [b"partial"],
        headers={"content-type": "audio/mpeg"},
        stream_error=httpx.ReadError("connection reset"),
    )
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    dest = tmp_path / "broken.mp3"

    with pytest.raises(download_module.DownloadError) as excinfo:
        await download_module.download_to_file(
            "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
        )

    assert excinfo.value.status_code is None
    assert excinfo.value.too_large is False
    assert not dest.exists()


async def test_download_to_file_rejects_invalid_url_without_transport(monkeypatch, tmp_path) -> None:
    """非 http/https 地址在建连前就失败，不取客户端也不创建临时文件。"""
    called: list[str] = []
    monkeypatch.setattr(
        download_module,
        "get_download_client",
        lambda url: called.append(url) or (_ for _ in ()).throw(AssertionError("不应建连")),
    )
    dest = tmp_path / "out.mp3"

    with pytest.raises(download_module.DownloadError) as excinfo:
        await download_module.download_to_file(
            "ftp://example.com/a.mp3", max_bytes=1024, dest_path=dest
        )

    assert excinfo.value.status_code is None
    assert called == []
    assert not dest.exists()


async def test_download_to_file_treats_missing_content_type_as_empty(monkeypatch, tmp_path) -> None:
    """响应缺 Content-Type 头时返回空串（由调用方决定按未指定处理），非数字 Content-Length 忽略。"""
    client = _Client([b"ok"], headers={"content-length": "not-a-number"})
    monkeypatch.setattr(download_module, "get_download_client", lambda url: client)
    dest = tmp_path / "out.mp3"

    info = await download_module.download_to_file(
        "http://example.com/a.mp3", max_bytes=1024, dest_path=dest
    )

    assert info == download_module.DownloadInfo(size_bytes=2, content_type="")
    assert dest.read_bytes() == b"ok"
