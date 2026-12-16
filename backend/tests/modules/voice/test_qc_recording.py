"""录音拉取与转写单元测试：地址取值、上限 / 格式校验、下载错误映射、ASR 转写与并发闸门。"""

import asyncio
import tempfile
from pathlib import Path
from typing import Any

import pytest

from app.config.setting import settings
from app.core.clients.asr import AsrError, AsrResult
from app.core.clients.download import DownloadError, DownloadInfo
from app.core.exceptions import CustomException
from app.modules.voice.qc_job import recording as recording_module

WAV_BYTES = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 16
MP3_FRAME_BYTES = b"\xff\xfb\x90\x00" + b"\x00" * 16


def _recording(**overrides: Any) -> dict[str, Any]:
    """构造合法 MP3 录音引用字典，按用例覆盖字段。"""
    data: dict[str, Any] = {
        "call_id": "call-demo",
        "url": "https://storage.example.com/recording.mp3",
        "duration_sec": 60,
        "size_bytes": 960000,
        "format": "mp3",
    }
    data.update(overrides)
    return data


def _isolate_temp_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Path]:
    """把录音临时文件创建重定向到 tmp_path 并记录路径，便于断言失败清理。"""
    created: list[Path] = []
    original = tempfile.mkstemp

    def _mkstemp(*, prefix: str = "", suffix: str = "") -> tuple[int, str]:
        """在 tmp_path 下建临时文件并记录路径。"""
        fd, raw = original(prefix=prefix, suffix=suffix, dir=tmp_path)
        created.append(Path(raw))
        return fd, raw

    monkeypatch.setattr(recording_module.tempfile, "mkstemp", _mkstemp)
    return created


def _patch_download(
    monkeypatch: pytest.MonkeyPatch,
    *,
    payload: bytes = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 16,
    content_type: str = "audio/mpeg",
    error: Exception | None = None,
) -> list[dict[str, Any]]:
    """替换 core 流式下载：写夹具字节并返回 DownloadInfo，或抛预置异常。"""
    calls: list[dict[str, Any]] = []

    async def _fake_download_to_file(
        url: str, *, max_bytes: int, dest_path: Path, timeout: float | None = None
    ) -> DownloadInfo:
        """记录调用、写出夹具字节并按需抛异常。"""
        calls.append({"url": url, "max_bytes": max_bytes, "dest_path": dest_path})
        if error is not None:
            raise error
        dest_path.write_bytes(payload)
        return DownloadInfo(size_bytes=len(payload), content_type=content_type)

    monkeypatch.setattr(recording_module, "download_to_file", _fake_download_to_file)
    return calls


class _FakeAsr:
    """替身 ASR 客户端：记录转写入参并返回固定结果或抛预置异常。"""

    def __init__(self, *, text: str = " 转写内容 ", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def transcribe(
        self, audio: Any, *, filename: str | None = None, content_type: str | None = None
    ) -> AsrResult:
        """记录入参并返回预置转写文本（或抛预置异常）。"""
        self.calls.append(
            {"audio": audio, "filename": filename, "content_type": content_type}
        )
        if self.error is not None:
            raise self.error
        return AsrResult(text=self.text)


def _patch_asr(monkeypatch: pytest.MonkeyPatch, client: _FakeAsr) -> None:
    """把录音模块取 ASR 客户端的入口换成替身。"""
    monkeypatch.setattr(recording_module, "get_asr_client", lambda: client)


def test_recording_error_uses_contract_messages_and_formatted() -> None:
    """错误码映射固定文案，formatted 为 06 试跑投影用的「码值：文案」。"""
    error = recording_module.RecordingError(recording_module.AUDIO_URL_EXPIRED)
    assert error.code == "AUDIO_URL_EXPIRED"
    assert error.message == "录音地址已失效，需重新下发地址后再质检"
    assert str(error) == error.message
    assert error.formatted == "AUDIO_URL_EXPIRED：录音地址已失效，需重新下发地址后再质检"

    custom = recording_module.RecordingError("ASR_FAILED", "自定义说明")
    assert custom.message == "自定义说明"
    assert custom.formatted == "ASR_FAILED：自定义说明"
    assert set(recording_module.ERROR_MESSAGES) == {
        "AUDIO_URL_EXPIRED",
        "AUDIO_DOWNLOAD_FAILED",
        "AUDIO_FORMAT_UNSUPPORTED",
        "AUDIO_TOO_LARGE",
        "ASR_FAILED",
        "TRANSCRIPT_EMPTY",
    }


def test_recording_url_prefers_oss_then_udesk_then_url() -> None:
    """地址优先级 oss_url → udesk_url → url，取第一个非空字符串并去两端空白。"""
    assert (
        recording_module.recording_url(
            {
                "oss_url": "  https://oss/a.mp3 ",
                "udesk_url": "https://udesk/a.mp3",
                "url": "https://plain/a.mp3",
            }
        )
        == "https://oss/a.mp3"
    )
    assert (
        recording_module.recording_url(
            {"oss_url": "   ", "udesk_url": "https://udesk/a.mp3", "url": "https://plain/a.mp3"}
        )
        == "https://udesk/a.mp3"
    )
    assert recording_module.recording_url({"url": "https://plain/a.mp3"}) == "https://plain/a.mp3"
    assert recording_module.recording_url({"oss_url": None, "udesk_url": 123, "url": ""}) == ""
    assert recording_module.recording_url({}) == ""


async def test_download_recording_success_persists_temp_file_and_detects_mp3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """下载成功：流式落盘到临时文件，按文件头识别 MP3 并返回规范化 Content-Type 与字节数。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)
    calls = _patch_download(monkeypatch, content_type="audio/mpeg")
    monkeypatch.setattr(settings, "VOICE_QC_MAX_RECORDING_BYTES", 4096)

    downloaded = await recording_module.download_recording(_recording(size_bytes=26))

    try:
        assert downloaded.format == "mp3"
        assert downloaded.content_type == "audio/mpeg"
        assert downloaded.size_bytes == 26
        assert downloaded.path == created[0]
        assert downloaded.path.exists()
        assert downloaded.path.read_bytes().startswith(b"ID3")
        assert calls[0]["url"] == "https://storage.example.com/recording.mp3"
        assert calls[0]["max_bytes"] == 4096
        assert calls[0]["dest_path"] == downloaded.path
    finally:
        downloaded.path.unlink(missing_ok=True)


async def test_download_recording_detects_wav_and_frame_sync_mp3_and_canonical_types(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """WAV 魔数与非 ID3 的 MP3 帧同步头都能识别；Content-Type 规范化成 audio/wav / audio/mpeg。"""
    _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch, payload=WAV_BYTES, content_type="audio/x-wav; charset=binary")
    wav = await recording_module.download_recording(
        _recording(url="https://storage.example.com/recording.wav", format="wav")
    )
    try:
        assert wav.format == "wav"
        assert wav.content_type == "audio/wav"
    finally:
        wav.path.unlink(missing_ok=True)

    _patch_download(
        monkeypatch, payload=MP3_FRAME_BYTES, content_type="application/octet-stream"
    )
    mp3 = await recording_module.download_recording(_recording(url="https://storage.example.com/noext"))
    try:
        assert mp3.format == "mp3"
        assert mp3.content_type == "audio/mpeg"
    finally:
        mp3.path.unlink(missing_ok=True)


@pytest.mark.parametrize(
    "recording_overrides",
    [
        {"url": ""},
        {"url": "ftp://storage.example.com/recording.mp3"},
        {"url": "not-a-url"},
    ],
)
async def test_download_recording_invalid_url_maps_to_audio_url_expired(
    monkeypatch: pytest.MonkeyPatch, recording_overrides: dict[str, Any]
) -> None:
    """空地址 / 非 http(s) / 无主机地址按地址失效处理，不触发下载。"""
    calls = _patch_download(monkeypatch)
    recording = _recording(**recording_overrides)
    if not recording["url"]:
        recording.pop("oss_url", None)

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_recording(recording)

    assert excinfo.value.code == recording_module.AUDIO_URL_EXPIRED
    assert calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"duration_sec": 7201},
        {"duration_sec": "61"},
        {"size_bytes": 2048},
        {"size_bytes": "2048"},
    ],
)
async def test_download_recording_declared_limits_exceeded_maps_to_audio_too_large(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any]
) -> None:
    """声明时长 / 体积（含数字串）超过上限时在下载前按 AUDIO_TOO_LARGE 失败。"""
    calls = _patch_download(monkeypatch)
    monkeypatch.setattr(settings, "VOICE_QC_MAX_RECORDING_SECONDS", 60)
    monkeypatch.setattr(settings, "VOICE_QC_MAX_RECORDING_BYTES", 1024)

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_recording(_recording(**overrides))

    assert excinfo.value.code == recording_module.AUDIO_TOO_LARGE
    assert calls == []


async def test_download_recording_declared_limits_at_boundary_are_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """声明值等于上限不拦截（只有严格大于才算超限）。"""
    _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch)
    monkeypatch.setattr(settings, "VOICE_QC_MAX_RECORDING_SECONDS", 60)
    monkeypatch.setattr(settings, "VOICE_QC_MAX_RECORDING_BYTES", 1024)

    downloaded = await recording_module.download_recording(
        _recording(duration_sec=60, size_bytes=1024)
    )
    downloaded.path.unlink(missing_ok=True)


@pytest.mark.parametrize(
    "overrides",
    [
        {"url": "https://storage.example.com/recording.ogg"},
        {"format": "amr"},
        {"url": "https://storage.example.com/recording.mp3", "format": "ogg"},
    ],
)
async def test_download_recording_declared_format_whitelist(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any]
) -> None:
    """URL 扩展名或声明 format 不在 WAV/MP3 白名单时下载前就按格式不支持失败。"""
    calls = _patch_download(monkeypatch)

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_recording(_recording(**overrides))

    assert excinfo.value.code == recording_module.AUDIO_FORMAT_UNSUPPORTED
    assert calls == []


async def test_download_recording_accepts_normalized_declared_format(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """声明 format 允许大小写、空白与前导点（.MP3 / mp3 归一后通过）。"""
    _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch)

    for raw_format in (".MP3", "MP3", " .mp3 "):
        downloaded = await recording_module.download_recording(_recording(format=raw_format))
        downloaded.path.unlink(missing_ok=True)


async def test_download_recording_rejects_unsupported_content_type_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """响应 Content-Type 不在白名单时按格式不支持失败，并删除已下载的临时文件。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch, content_type="video/mp4")

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_recording(_recording())

    assert excinfo.value.code == recording_module.AUDIO_FORMAT_UNSUPPORTED
    assert len(created) == 1
    assert not created[0].exists()


async def test_download_recording_rejects_invalid_magic_header_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Content-Type 未指定时以文件头魔数为准：非 WAV/MP3 魔数失败并删除临时文件。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch, payload=b"not-an-audio-file", content_type="")

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_recording(_recording())

    assert excinfo.value.code == recording_module.AUDIO_FORMAT_UNSUPPORTED
    assert len(created) == 1
    assert not created[0].exists()


async def test_download_recording_maps_download_error_to_contract_codes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DownloadError 映射：too_large → AUDIO_TOO_LARGE；401/403/404/410 → AUDIO_URL_EXPIRED；其余 → AUDIO_DOWNLOAD_FAILED，均清理残文件。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)

    cases: list[tuple[DownloadError, str]] = [
        (DownloadError("too big", too_large=True), recording_module.AUDIO_TOO_LARGE),
        (DownloadError("expired", status_code=401), recording_module.AUDIO_URL_EXPIRED),
        (DownloadError("expired", status_code=403), recording_module.AUDIO_URL_EXPIRED),
        (DownloadError("expired", status_code=404), recording_module.AUDIO_URL_EXPIRED),
        (DownloadError("expired", status_code=410), recording_module.AUDIO_URL_EXPIRED),
        (DownloadError("upstream", status_code=500), recording_module.AUDIO_DOWNLOAD_FAILED),
        (DownloadError("limited", status_code=429), recording_module.AUDIO_DOWNLOAD_FAILED),
        (DownloadError("network"), recording_module.AUDIO_DOWNLOAD_FAILED),
    ]
    for error, expected_code in cases:
        _patch_download(monkeypatch, error=error)
        with pytest.raises(recording_module.RecordingError) as excinfo:
            await recording_module.download_recording(_recording())
        assert excinfo.value.code == expected_code
        assert created and not created[-1].exists()

    assert all(not path.exists() for path in created)


async def test_transcribe_recording_passes_path_metadata_and_strips_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """转写传给 ASR 客户端临时文件路径与上传元信息，返回去除首尾空白后的文本。"""
    audio_path = tmp_path / "recording.mp3"
    audio_path.write_bytes(b"ID3-demo")
    downloaded = recording_module.DownloadedRecording(
        path=audio_path, format="mp3", content_type="audio/mpeg", size_bytes=8
    )
    client = _FakeAsr(text="  通话转写内容  ")
    _patch_asr(monkeypatch, client)

    text = await recording_module.transcribe_recording(downloaded)

    assert text == "通话转写内容"
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["audio"] == audio_path
    assert call["filename"] == "recording.mp3"
    assert call["content_type"] == "audio/mpeg"


@pytest.mark.parametrize("raw_text", ["", "   ", "\n\t "])
async def test_transcribe_recording_empty_text_maps_to_transcript_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw_text: str
) -> None:
    """转写结果为空或仅空白时按 TRANSCRIPT_EMPTY 失败。"""
    audio_path = tmp_path / "recording.wav"
    audio_path.write_bytes(WAV_BYTES)
    downloaded = recording_module.DownloadedRecording(
        path=audio_path, format="wav", content_type="audio/wav", size_bytes=len(WAV_BYTES)
    )
    _patch_asr(monkeypatch, _FakeAsr(text=raw_text))

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.transcribe_recording(downloaded)

    assert excinfo.value.code == recording_module.TRANSCRIPT_EMPTY


async def test_transcribe_recording_client_acquisition_failure_maps_to_asr_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """取不到 ASR 客户端（缺默认行 / 不可构造）按 ASR_FAILED 失败。"""
    audio_path = tmp_path / "recording.mp3"
    audio_path.write_bytes(b"ID3-demo")
    downloaded = recording_module.DownloadedRecording(
        path=audio_path, format="mp3", content_type="audio/mpeg", size_bytes=8
    )

    def _raise() -> Any:
        """模拟配置缺失时的 503 异常。"""
        raise CustomException(msg="语音识别服务 地址未配置", status_code=503)

    monkeypatch.setattr(recording_module, "get_asr_client", _raise)

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.transcribe_recording(downloaded)

    assert excinfo.value.code == recording_module.ASR_FAILED


async def test_transcribe_recording_upstream_error_maps_to_asr_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ASR 调用抛 AsrError 或任意异常都归一为 ASR_FAILED。"""
    audio_path = tmp_path / "recording.mp3"
    audio_path.write_bytes(b"ID3-demo")
    downloaded = recording_module.DownloadedRecording(
        path=audio_path, format="mp3", content_type="audio/mpeg", size_bytes=8
    )

    for error in (AsrError("upstream down", status_code=503), RuntimeError("boom")):
        _patch_asr(monkeypatch, _FakeAsr(error=error))
        with pytest.raises(recording_module.RecordingError) as excinfo:
            await recording_module.transcribe_recording(downloaded)
        assert excinfo.value.code == recording_module.ASR_FAILED


async def test_download_and_transcribe_removes_temp_file_on_success_and_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """组合入口：成功返回去空白文本并删临时文件；转写失败同样删除临时文件。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch)
    _patch_asr(monkeypatch, _FakeAsr(text="  转写全文  "))

    text = await recording_module.download_and_transcribe(_recording())
    assert text == "转写全文"
    assert len(created) == 1
    assert not created[0].exists()

    _patch_asr(monkeypatch, _FakeAsr(error=RuntimeError("asr down")))
    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_and_transcribe(_recording())
    assert excinfo.value.code == recording_module.ASR_FAILED
    assert len(created) == 2
    assert not created[1].exists()


async def test_download_and_transcribe_download_failure_cleans_temp_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """组合入口：下载失败时不调 ASR，且清理建出的空临时文件。"""
    created = _isolate_temp_files(monkeypatch, tmp_path)
    _patch_download(monkeypatch, error=DownloadError("gone", status_code=404))
    client = _FakeAsr()
    _patch_asr(monkeypatch, client)

    with pytest.raises(recording_module.RecordingError) as excinfo:
        await recording_module.download_and_transcribe(_recording())

    assert excinfo.value.code == recording_module.AUDIO_URL_EXPIRED
    assert client.calls == []
    assert len(created) == 1
    assert not created[0].exists()


async def test_recording_slot_limits_concurrency_and_rebuilds_on_config_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发闸门限制同时在途的下载 / 转写数量，配置改动后重建并立即生效。"""
    monkeypatch.setattr(settings, "QC_ASR_CONCURRENCY", 2)
    active = 0
    peak = 0

    async def _worker() -> None:
        """占一个名额停留一会儿再释放，用于观测并发峰值。"""
        nonlocal active, peak
        async with recording_module.recording_slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

    await asyncio.gather(*(_worker() for _ in range(6)))
    assert peak == 2

    monkeypatch.setattr(settings, "QC_ASR_CONCURRENCY", 6)
    peak = 0
    await asyncio.gather(*(_worker() for _ in range(6)))
    assert peak == 6

    monkeypatch.setattr(settings, "QC_ASR_CONCURRENCY", 0)
    peak = 0
    await asyncio.gather(*(_worker() for _ in range(3)))
    assert peak == 1
