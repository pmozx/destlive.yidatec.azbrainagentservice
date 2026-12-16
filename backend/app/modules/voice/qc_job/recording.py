"""语音质检录音拉取与转写：流式落盘、格式/上限校验、ASR 调用与错误码归一。

约定：

1. **不落 S3、不写库**：录音字节流式写入进程本地临时文件，由调用方在步骤/任务结束时删除；
   续跑重试会重新下载（临时文件不跨轮次复用）；
2. **下载复用 core 流式下载客户端**（``core.clients.download``），错误按 v3 契约码表映射：
   地址非法 / HTTP 401/403/404/410 → ``AUDIO_URL_EXPIRED``；声明或实拉超限 → ``AUDIO_TOO_LARGE``；
   扩展名 / Content-Type / 文件头不在 WAV/MP3 白名单 → ``AUDIO_FORMAT_UNSUPPORTED``；
   其余网络/5xx/超时 → ``AUDIO_DOWNLOAD_FAILED``；
3. **转写走统一 ASR 客户端**（配置表默认 ``asr`` 行）：调用失败 → ``ASR_FAILED``；
   成功但文本为空（含仅空白）→ ``TRANSCRIPT_EMPTY``；
4. **下载与转写共享进程内并发闸门**（``QC_ASR_CONCURRENCY``，默认 2）：控制同时在途的
   录音拉取与 ASR 调用数量，闸门按事件循环隔离（测试多 loop 互不串扰）。
"""

import asyncio
import os
import tempfile
import urllib.parse
import weakref
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config.setting import settings
from app.core.clients import get_asr_client
from app.core.clients.download import DownloadError, download_to_file
from app.core.logger import logger

AUDIO_URL_EXPIRED = "AUDIO_URL_EXPIRED"
AUDIO_DOWNLOAD_FAILED = "AUDIO_DOWNLOAD_FAILED"
AUDIO_FORMAT_UNSUPPORTED = "AUDIO_FORMAT_UNSUPPORTED"
AUDIO_TOO_LARGE = "AUDIO_TOO_LARGE"
ASR_FAILED = "ASR_FAILED"
TRANSCRIPT_EMPTY = "TRANSCRIPT_EMPTY"

#: 与 GSI v3 契约码表逐字一致的固定文案（02 查询 / 03 回调 / 06 试跑共用）
ERROR_MESSAGES: dict[str, str] = {
    AUDIO_URL_EXPIRED: "录音地址已失效，需重新下发地址后再质检",
    AUDIO_DOWNLOAD_FAILED: "录音下载失败：来源服务暂时不可用",
    AUDIO_FORMAT_UNSUPPORTED: "音频格式不受支持：仅支持 WAV/MP3 8k–48k",
    AUDIO_TOO_LARGE: "录音超过允许上限",
    ASR_FAILED: "录音转写失败：转写服务不可用",
    TRANSCRIPT_EMPTY: "转写文本为空，无法执行规则判定",
}

#: 录音地址在任务里可能出现的字段（按优先级取第一个非空值）
_URL_FIELDS: tuple[str, ...] = ("oss_url", "udesk_url", "url")
#: 取不到文件即按地址失效处理的 HTTP 状态（过期签名 / 无权限 / 不存在 / 已删除）
_EXPIRED_STATUS_CODES: frozenset[int] = frozenset({401, 403, 404, 410})
_ALLOWED_FORMATS: frozenset[str] = frozenset({"mp3", "wav"})
_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".wav"})
_CONTENT_TYPE_TO_FORMAT: dict[str, str] = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/vnd.wave": "wav",
}
_UNSPECIFIED_CONTENT_TYPES: frozenset[str] = frozenset(
    {"", "application/octet-stream", "binary/octet-stream"}
)
_CANONICAL_CONTENT_TYPES: dict[str, str] = {"mp3": "audio/mpeg", "wav": "audio/wav"}

#: 按事件循环隔离的并发闸门：loop → (名额上限, 信号量)；配置改动后自动重建
_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)


class RecordingError(Exception):
    """录音下载 / 转写失败：携带 v3 错误码与契约固定文案。"""

    def __init__(self, code: str, message: str | None = None) -> None:
        text = ERROR_MESSAGES.get(code, "") if message is None else message
        super().__init__(text)
        self.code = code
        self.message = text

    @property
    def formatted(self) -> str:
        """06 试跑 ``error_message`` / 投影 ``reason`` 用的 ``码值：文案`` 形式。"""
        return f"{self.code}：{self.message}"


@dataclass(frozen=True, slots=True)
class DownloadedRecording:
    """已落盘的临时录音文件与格式元信息。"""

    path: Path
    format: str
    content_type: str
    size_bytes: int


@asynccontextmanager
async def recording_slot() -> AsyncIterator[None]:
    """录音处理进程内并发闸门：同一事件循环内下载与转写共享 ``QC_ASR_CONCURRENCY`` 个名额。"""
    loop = asyncio.get_running_loop()
    limit = max(1, int(settings.QC_ASR_CONCURRENCY))
    entry = _gates.get(loop)
    if entry is None or entry[0] != limit:
        entry = (limit, asyncio.Semaphore(limit))
        _gates[loop] = entry
    async with entry[1]:
        yield


def recording_url(recording: Mapping[str, Any]) -> str:
    """按优先级取录音地址：``oss_url`` → ``udesk_url`` → ``url``，取第一个非空值。

    Args:
        recording: ``qc_job.recording`` 的录音引用字典。

    Returns:
        str: 录音地址；全部为空时返回空串。
    """
    for key in _URL_FIELDS:
        value = recording.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


async def download_recording(recording: Mapping[str, Any]) -> DownloadedRecording:
    """拉取录音到本地临时文件并校验上限与格式（WAV / MP3 白名单 + 文件头魔数）。

    Args:
        recording: ``qc_job.recording`` 的录音引用字典（含地址、时长、声明体积与格式）。

    Returns:
        DownloadedRecording: 临时文件路径、识别出的格式、规范化 Content-Type 与实拉字节数。

    Raises:
        RecordingError: 地址失效 / 下载失败 / 超限 / 格式不受支持；失败时已清理临时文件。
    """
    url = recording_url(recording)
    _validate_url(url)
    _validate_limits(recording)
    _validate_declared_format(recording, url)

    suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if suffix not in _ALLOWED_EXTENSIONS:
        suffix = ""
    fd, raw_path = tempfile.mkstemp(prefix="qc-recording-", suffix=suffix)
    os.close(fd)
    dest = Path(raw_path)
    try:
        async with recording_slot():
            info = await download_to_file(
                url,
                max_bytes=settings.VOICE_QC_MAX_RECORDING_BYTES,
                dest_path=dest,
            )
    except DownloadError as exc:
        _unlink_quiet(dest)
        raise _map_download_error(exc) from exc
    except BaseException:
        _unlink_quiet(dest)
        raise
    try:
        _validate_content_type(info.content_type)
        detected = _detect_format(dest)
    except BaseException:
        _unlink_quiet(dest)
        raise
    return DownloadedRecording(
        path=dest,
        format=detected,
        content_type=_CANONICAL_CONTENT_TYPES[detected],
        size_bytes=info.size_bytes,
    )


async def transcribe_recording(downloaded: DownloadedRecording) -> str:
    """调用默认 ``asr`` 行对应的语音识别客户端转写本地临时录音。

    Args:
        downloaded: :func:`download_recording` 返回的已落盘录音。

    Returns:
        str: 去除首尾空白后的非空转写全文。

    Raises:
        RecordingError: 客户端不可用 / 调用失败（``ASR_FAILED``）或转写文本为空（``TRANSCRIPT_EMPTY``）。
    """
    try:
        client = get_asr_client()
    except Exception as exc:  # noqa: BLE001 缺默认行 / 行不可构造都按转写失败归口
        logger.warning("获取语音识别客户端失败，按转写失败处理：{}", exc)
        raise RecordingError(ASR_FAILED) from exc
    try:
        async with recording_slot():
            result = await client.transcribe(
                downloaded.path,
                filename=f"recording.{downloaded.format}",
                content_type=downloaded.content_type,
            )
    except Exception as exc:  # noqa: BLE001 上游失败对外统一归一为 ASR_FAILED
        logger.warning("语音转写调用失败：path={} error={}", downloaded.path, exc)
        raise RecordingError(ASR_FAILED) from exc
    text = (result.text or "").strip()
    if not text:
        raise RecordingError(TRANSCRIPT_EMPTY)
    return text


async def download_and_transcribe(recording: Mapping[str, Any]) -> str:
    """同步试跑用组合入口：下载到临时文件 → 转写 → 结束即删临时文件（不落 S3、不写库）。

    Args:
        recording: ``qc_job.recording`` 形态的录音引用字典。

    Returns:
        str: 去除首尾空白后的非空转写全文。

    Raises:
        RecordingError: 下载或转写失败（已清理临时文件）。
    """
    downloaded = await download_recording(recording)
    try:
        return await transcribe_recording(downloaded)
    finally:
        _unlink_quiet(downloaded.path)


def _validate_url(url: str) -> None:
    """校验录音地址非空且为 http/https；空地址与非法地址都按地址失效处理。"""
    if not url:
        raise RecordingError(AUDIO_URL_EXPIRED)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RecordingError(AUDIO_URL_EXPIRED)


def _validate_limits(recording: Mapping[str, Any]) -> None:
    """校验声明时长与声明体积：任一超过配置上限都在下载前按 ``AUDIO_TOO_LARGE`` 失败。"""
    duration = _number(recording.get("duration_sec"))
    if duration is not None and duration > settings.VOICE_QC_MAX_RECORDING_SECONDS:
        raise RecordingError(AUDIO_TOO_LARGE)
    size = _number(recording.get("size_bytes"))
    if size is not None and size > settings.VOICE_QC_MAX_RECORDING_BYTES:
        raise RecordingError(AUDIO_TOO_LARGE)


def _validate_declared_format(recording: Mapping[str, Any], url: str) -> None:
    """校验 URL 扩展名与声明的 ``format``：仅接受 WAV / MP3（缺省项留待 Content-Type 与魔数判断）。"""
    suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if suffix and suffix not in _ALLOWED_EXTENSIONS:
        raise RecordingError(AUDIO_FORMAT_UNSUPPORTED)
    raw_format = recording.get("format")
    if raw_format is None:
        return
    normalized = str(raw_format).strip().lower().lstrip(".")
    if normalized and normalized not in _ALLOWED_FORMATS:
        raise RecordingError(AUDIO_FORMAT_UNSUPPORTED)


def _validate_content_type(content_type: str) -> None:
    """校验响应 Content-Type：空 / octet-stream 视为未指定，其余必须在 WAV/MP3 白名单内。"""
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in _UNSPECIFIED_CONTENT_TYPES:
        return
    if media_type not in _CONTENT_TYPE_TO_FORMAT:
        raise RecordingError(AUDIO_FORMAT_UNSUPPORTED)


def _detect_format(path: Path) -> str:
    """按文件头魔数判定真实音频格式（WAV ``RIFF....WAVE`` / MP3 ``ID3`` 或帧同步头）。"""
    with path.open("rb") as handle:
        head = handle.read(12)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "mp3"
    raise RecordingError(AUDIO_FORMAT_UNSUPPORTED)


def _map_download_error(exc: DownloadError) -> RecordingError:
    """把 core 下载异常映射为契约错误码：超限 / 地址失效 / 其余来源故障。"""
    if exc.too_large:
        return RecordingError(AUDIO_TOO_LARGE)
    if exc.status_code in _EXPIRED_STATUS_CODES:
        return RecordingError(AUDIO_URL_EXPIRED)
    return RecordingError(AUDIO_DOWNLOAD_FAILED)


def _number(value: Any) -> float | None:
    """把 JSON 里可能出现的数值/数字串转成浮点数；类型不对或为空返回 ``None``。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _unlink_quiet(path: Path) -> None:
    """删除临时录音文件；删除失败只告警，不覆盖原始失败原因。"""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("清理质检录音临时文件失败：path={} error={}", path, exc)


__all__ = [
    "AUDIO_DOWNLOAD_FAILED",
    "AUDIO_FORMAT_UNSUPPORTED",
    "AUDIO_TOO_LARGE",
    "AUDIO_URL_EXPIRED",
    "ASR_FAILED",
    "ERROR_MESSAGES",
    "TRANSCRIPT_EMPTY",
    "DownloadedRecording",
    "RecordingError",
    "download_and_transcribe",
    "download_recording",
    "recording_slot",
    "recording_url",
    "transcribe_recording",
]
