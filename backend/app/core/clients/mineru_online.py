"""公网 mineru.net v4 解析适配器：私有化 MinerU 失败时的显式兜底。

协议与官方公开 API 一致（``https://mineru.net/api/v4``）：

1. ``POST /file-urls/batch`` 申请预签名上传地址；
2. 直接 ``PUT`` 文件字节到预签名地址（不带 Authorization，避免 token 泄露给存储域名）；
3. 轮询 ``GET /extract-results/batch/{batch_id}`` 直至 ``done`` / ``failed``；
4. 下载 ``full_zip_url`` 结果包，在内存中读取 ``full.md``、``*_content_list.json``、
   ``layout.json`` 与图片，并转换为规范分页结构。

为什么不复用旧 ``mineru-open-sdk``：它与当前官方 ``mineru==4.4.6`` 共用顶层包名 ``mineru``，
无法同时安装；兜底协议面很小，直接用现有 ``httpx`` 实现即可避免依赖冲突。该适配器只由
``MineruClient`` 在显式开启 ``MINERU_FALLBACK_ENABLE`` 且主路径发生资源/临时故障时调用。
"""

import io
import json
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore, Lock
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import status

from app.config.setting import settings
from app.core.exceptions import CustomException

DEFAULT_ONLINE_BASE_URL = "https://mineru.net/api/v4"
DEFAULT_POLL_INTERVAL_SECONDS = 3.0

#: 公网结果包解压后允许读取的最大字节数，防止异常压缩包占满内存
_MAX_RESULT_BYTES = 512 * 1024 * 1024

_IMAGE_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".tif", ".tiff"}
)
_AUTH_ERROR_CODES = frozenset({"A0202", "A0211"})
_NAME_ERROR_CODES = frozenset({"-500", "-60005", "-60006"})
_QUOTA_ERROR_CODES = frozenset({"-60018", "-60019"})
_PENDING_STATES = frozenset({"waiting-file", "waiting_file", "pending", "running", "converting", "queued"})


@dataclass(frozen=True)
class MineruOnlineConfig:
    """公网 mineru.net 兜底配置快照。"""

    enabled: bool = False
    base_url: str = DEFAULT_ONLINE_BASE_URL
    api_token: str = ""
    model: str = "vlm"
    is_ocr: bool = True
    language: str = "ch"
    timeout: float = 1800.0
    max_concurrency: int = 1

    @classmethod
    def from_settings(cls) -> "MineruOnlineConfig":
        """从全局配置读取一次，构造不可变配置快照。

        Returns:
            MineruOnlineConfig: 已归一化（去空白、去尾部斜杠、并发至少为 1）的配置。
        """
        return cls(
            enabled=bool(settings.MINERU_FALLBACK_ENABLE),
            base_url=(settings.MINERU_FALLBACK_BASE_URL or DEFAULT_ONLINE_BASE_URL).strip().rstrip("/"),
            api_token=(settings.MINERU_FALLBACK_API_TOKEN or "").strip(),
            model=(settings.MINERU_FALLBACK_MODEL or "vlm").strip(),
            is_ocr=bool(settings.MINERU_FALLBACK_OCR),
            language=(settings.MINERU_FALLBACK_LANGUAGE or "ch").strip(),
            timeout=float(settings.MINERU_FALLBACK_TIMEOUT),
            max_concurrency=max(1, int(settings.MINERU_FALLBACK_MAX_CONCURRENCY or 1)),
        )


@dataclass(frozen=True)
class MineruOnlinePage:
    """公网兜底解析的单页结果，``page_no`` 从 1 起。"""

    page_no: int
    markdown: str


@dataclass(frozen=True)
class MineruOnlineImage:
    """公网结果包中的内嵌图片。"""

    name: str
    data: bytes


@dataclass(frozen=True)
class MineruOnlineResult:
    """公网 mineru.net 解析产物（由 ``MineruClient`` 再映射为 ``MineruDocument``）。"""

    markdown: str
    pages: tuple[MineruOnlinePage, ...]
    content_list: list[dict[str, Any]]
    images: tuple[MineruOnlineImage, ...]
    page_count: int
    filename: str
    task_id: str
    mode: str
    model: str
    elapsed_ms: int
    middle_json: dict[str, Any]


class MineruOnlineError(CustomException):
    """公网 mineru.net 兜底异常；``reason`` 只用于日志归因。"""

    def __init__(
        self,
        msg: str,
        *,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        reason: str = "",
        upstream_code: str = "",
    ) -> None:
        super().__init__(msg=msg, status_code=status_code)
        self.reason = reason
        self.upstream_code = upstream_code


class ProcessParseGate:
    """进程级解析并发闸门：按并发上限惰性创建信号量，配置变化时重建。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._semaphore: BoundedSemaphore | None = None
        self._limit = 0

    @contextmanager
    def slot(self, limit: int) -> Iterator[None]:
        """占据一个受限解析槽位。

        Args:
            limit: 当前并发上限（小于 1 时按 1 处理）。

        Yields:
            None: 占据槽位期间执行解析调用。
        """
        normalized = max(1, int(limit or 1))
        with self._lock:
            if self._semaphore is None or self._limit != normalized:
                self._semaphore = BoundedSemaphore(normalized)
                self._limit = normalized
            semaphore = self._semaphore
        with semaphore:
            yield


_ONLINE_PARSE_GATE = ProcessParseGate()


def _ensure_online_config(config: MineruOnlineConfig, filename: str) -> None:
    """校验公网兜底配置：必须显式开启、有 token 且只允许访问 mineru.net。

    Args:
        config: 公网兜底配置快照。
        filename: 当前解析文件名，仅用于错误文案。

    Raises:
        MineruOnlineError: 配置缺失或基址不合法时抛 503。
    """
    if not config.enabled:
        raise MineruOnlineError(
            msg=f"MinerU 公网兜底未启用：{filename}",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            reason="config",
        )
    if not config.api_token:
        raise MineruOnlineError(
            msg="MinerU 公网兜底鉴权未配置：请设置 MINERU_FALLBACK_API_TOKEN",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            reason="config",
        )
    raw = (config.base_url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "mineru.net" or host.endswith(".mineru.net")):
        raise MineruOnlineError(
            msg="MinerU 公网兜底地址必须是 https://mineru.net 域名，禁止把 token 发往其他地址",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            reason="config",
        )
    if config.timeout <= 0:
        raise MineruOnlineError(
            msg="MinerU 公网兜底超时配置必须为正数（秒）",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            reason="config",
        )


def _safe_message(value: Any) -> str:
    """把上游错误信息压成单行并按长度截断，避免日志与用户文案被长文本拖垮。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:300]


def _safe_member_name(raw_name: str) -> str:
    """归一化结果包成员路径：去掉绝对路径与 ``..``，只保留相对路径。"""
    parts = [part for part in raw_name.replace("\\", "/").split("/") if part not in {"", ".", ".."}]
    return "/".join(parts)


def _item_markdown(item: dict[str, Any]) -> str:
    """把内容列表中的单个版面块渲染为页内 Markdown。

    Args:
        item: MinerU ``content_list`` 的单个条目。

    Returns:
        str: 该条目的 Markdown 片段；无可用文本时为空串。
    """
    block_type = str(item.get("type") or "").strip().lower()
    if block_type == "image":
        path = str(item.get("img_path") or item.get("image_path") or "").strip()
        caption = item.get("image_caption") or item.get("caption")
        if isinstance(caption, list):
            caption_text = " ".join(str(part).strip() for part in caption if str(part).strip())
        else:
            caption_text = str(caption or "").strip()
        if path:
            return f"![{caption_text}]({path})"
        return caption_text
    if block_type == "table":
        caption = item.get("table_caption")
        caption_text = (
            " ".join(str(part).strip() for part in caption if str(part).strip())
            if isinstance(caption, list)
            else str(caption or "").strip()
        )
        body = item.get("table_body") or item.get("html") or item.get("text")
        body_text = body.strip() if isinstance(body, str) else ""
        if caption_text and body_text:
            return f"{caption_text}\n\n{body_text}"
        return body_text or caption_text
    if block_type == "equation":
        for key in ("text", "latex", "equation"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    if block_type == "list" and isinstance(item.get("list_items"), list):
        rows = [str(row).strip() for row in item["list_items"] if str(row).strip()]
        if rows:
            return "\n".join(f"- {row}" for row in rows)
    for key in ("text", "content", "code_body", "html"):
        value = item.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        text = value.strip()
        if key == "text" and (block_type in {"title", "heading"} or item.get("text_level")):
            try:
                level = min(max(int(item.get("text_level") or 1), 1), 6)
            except (TypeError, ValueError):
                level = 1
            if not text.startswith("#"):
                text = f"{'#' * level} {text}"
        return text
    return ""


def _pick_member(names: list[str], preferred: tuple[str, ...]) -> str | None:
    """按优先级挑出结果包成员：先精确匹配 basename，再匹配后缀，最后兜底排序。"""
    by_base = {PurePosixPath(name).name.lower(): name for name in names}
    for candidate in preferred:
        if candidate in by_base:
            return by_base[candidate]
    return None


def _parse_json_member(payload: bytes, *, filename: str, member: str) -> Any:
    """解析结果包内的 JSON 文件，异常时折算为 502。"""
    try:
        return json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MineruOnlineError(
            msg=f"MinerU 公网兜底结果包 JSON 解析失败（{member}）：{filename}",
            reason="result",
        ) from exc


def _build_result(
    zip_bytes: bytes,
    *,
    filename: str,
    batch_id: str,
    total_pages: int,
    elapsed_ms: int,
    config: MineruOnlineConfig,
) -> MineruOnlineResult:
    """从 ``full_zip_url`` 下载的压缩包构建规范化解析结果。

    Args:
        zip_bytes: 结果 ZIP 原始字节。
        filename: 解析文件名。
        batch_id: 公网任务批次 ID。
        total_pages: 上游进度中的总页数（可能为 0）。
        elapsed_ms: 本次兜底耗时（毫秒）。
        config: 公网兜底配置快照。

    Returns:
        MineruOnlineResult: 规范化解析产物。

    Raises:
        MineruOnlineError: 压缩包损坏、缺少正文或 JSON 非法时抛 502。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise MineruOnlineError(
            msg=f"MinerU 公网兜底结果包损坏：{filename}",
            reason="result",
        ) from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if sum(max(0, int(info.file_size or 0)) for info in infos) > _MAX_RESULT_BYTES:
            raise MineruOnlineError(
                msg=f"MinerU 公网兜底结果包过大：{filename}",
                reason="result",
            )
        files: dict[str, bytes] = {}
        names: list[str] = []
        for info in infos:
            name = _safe_member_name(info.filename)
            if not name or name in files:
                continue
            try:
                files[name] = archive.read(info)
            except (OSError, zipfile.BadZipFile) as exc:
                raise MineruOnlineError(
                    msg=f"MinerU 公网兜底结果包读取失败：{filename}",
                    reason="result",
                ) from exc
            names.append(name)

    markdown_name = _pick_member(names, ("full.md", "markdown.md"))
    if markdown_name is None:
        markdown_candidates = sorted(
            name for name in names if name.lower().endswith(".md")
        )
        markdown_name = markdown_candidates[0] if markdown_candidates else None
    markdown = (
        files.get(markdown_name, b"").decode("utf-8-sig", errors="replace").strip()
        if markdown_name
        else ""
    )
    if not markdown:
        raise MineruOnlineError(
            msg=f"MinerU 公网兜底解析结果为空：{filename}",
            status_code=status.HTTP_502_BAD_GATEWAY,
            reason="empty",
        )

    content_name = _pick_member(names, ("content_list.json",))
    if content_name is None:
        content_candidates = sorted(
            name
            for name in names
            if PurePosixPath(name).name.lower().endswith("_content_list.json")
        )
        content_name = content_candidates[0] if content_candidates else None
    content_list: list[dict[str, Any]] = []
    if content_name is not None:
        raw_content = _parse_json_member(
            files[content_name], filename=filename, member=content_name
        )
        if isinstance(raw_content, dict):
            raw_content = raw_content.get("content_list")
        if not isinstance(raw_content, list):
            raise MineruOnlineError(
                msg=f"MinerU 公网兜底 content_list 格式非法：{filename}",
                reason="result",
            )
        content_list = [item for item in raw_content if isinstance(item, dict)]

    layout_name = _pick_member(names, ("layout.json", "middle_json.json"))
    if layout_name is None:
        layout_candidates = sorted(
            name
            for name in names
            if PurePosixPath(name).name.lower().endswith("_middle.json")
        )
        layout_name = layout_candidates[0] if layout_candidates else None
    middle_json: dict[str, Any] = {}
    if layout_name is not None:
        raw_layout = _parse_json_member(
            files[layout_name], filename=filename, member=layout_name
        )
        if isinstance(raw_layout, dict):
            middle_json = raw_layout
        else:
            raise MineruOnlineError(
                msg=f"MinerU 公网兜底 layout.json 格式非法：{filename}",
                reason="result",
            )

    page_parts: dict[int, list[str]] = {}
    max_page_idx = -1
    for item in content_list:
        raw_idx = item.get("page_idx")
        try:
            page_idx = max(0, int(raw_idx))
        except (TypeError, ValueError):
            page_idx = 0
        max_page_idx = max(max_page_idx, page_idx)
        segment = _item_markdown(item)
        if segment:
            page_parts.setdefault(page_idx, []).append(segment)

    page_count = max(max_page_idx + 1, max(0, int(total_pages or 0)))
    if page_count <= 0:
        page_count = 1
    pages = tuple(
        MineruOnlinePage(
            page_no=index + 1,
            markdown="\n\n".join(page_parts.get(index, [])).strip(),
        )
        for index in range(page_count)
    )
    if not any(page.markdown for page in pages):
        pages = (MineruOnlinePage(page_no=1, markdown=markdown),)
        page_count = 1

    images = tuple(
        MineruOnlineImage(name=name, data=files[name])
        for name in sorted(names)
        if PurePosixPath(name).suffix.lower() in _IMAGE_SUFFIXES
    )
    return MineruOnlineResult(
        markdown=markdown,
        pages=pages,
        content_list=content_list,
        images=images,
        page_count=page_count,
        filename=filename,
        task_id=batch_id,
        mode=config.model,
        model=f"mineru.net-{config.model}",
        elapsed_ms=elapsed_ms,
        middle_json=middle_json,
    )


class MineruOnlineClient:
    """公网 mineru.net v4 解析客户端（仅在显式开启兜底时使用）。"""

    service_name = "MinerU 公网兜底服务"

    def __init__(
        self,
        config: MineruOnlineConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        poll_interval: float | None = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self.poll_interval = (
            DEFAULT_POLL_INTERVAL_SECONDS
            if poll_interval is None
            else max(0.0, float(poll_interval))
        )

    def _auth_headers(self) -> dict[str, str]:
        """只给 ``mineru.net`` API 请求带 token，不用于预签名上传/下载。"""
        return {
            "Authorization": f"Bearer {self.config.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _timeout_error(self, filename: str) -> MineruOnlineError:
        """构造超时异常（504）。"""
        return MineruOnlineError(
            msg=f"{self.service_name} 解析超时（{self.config.timeout:g} 秒）：{filename}",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            reason="timeout",
        )

    def _remaining(self, started: float, filename: str) -> float:
        """计算本轮剩余可用时间；耗尽即抛 504。"""
        remaining = self.config.timeout - (time.perf_counter() - started)
        if remaining <= 0:
            raise self._timeout_error(filename)
        return remaining

    def _request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        started: float,
        stage: str,
        filename: str,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        content: Any = None,
        follow_redirects: bool = False,
    ) -> httpx.Response:
        """发一次带总超时约束的请求，把网络异常归一为 504/503。"""
        remaining = self._remaining(started, filename)
        timeout = httpx.Timeout(remaining, connect=min(30.0, remaining))
        try:
            return client.request(
                method,
                url,
                headers=headers,
                json=json_body,
                content=content,
                timeout=timeout,
                follow_redirects=follow_redirects,
            )
        except httpx.TimeoutException as exc:
            raise self._timeout_error(filename) from exc
        except httpx.HTTPError as exc:
            raise MineruOnlineError(
                msg=f"{self.service_name} 网络异常（{stage}，{type(exc).__name__}）：{filename}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                reason="transport",
            ) from exc

    def _upstream_error(self, code: str, message: str, *, stage: str) -> MineruOnlineError:
        """把 mineru.net 业务错误码映射为可读异常（不包含 token/预签名 URL）。"""
        detail = _safe_message(message)
        code_text = code.strip() or "unknown"
        if code_text in _AUTH_ERROR_CODES:
            return MineruOnlineError(
                msg=f"{self.service_name} 鉴权失败（{code_text}）：请检查 MINERU_FALLBACK_API_TOKEN 是否有效",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                reason="auth",
                upstream_code=code_text,
            )
        if code_text in _NAME_ERROR_CODES:
            return MineruOnlineError(
                msg=f"{self.service_name} 请求被拒绝（{stage}，{code_text}）：{detail or '参数或文件不合法'}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                reason="input",
                upstream_code=code_text,
            )
        if code_text in _QUOTA_ERROR_CODES:
            return MineruOnlineError(
                msg=f"{self.service_name} 额度不足（{code_text}）：{detail or '今日解析额度已用尽'}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                reason="quota",
                upstream_code=code_text,
            )
        return MineruOnlineError(
            msg=f"{self.service_name} 失败（{stage}，code={code_text}）：{detail or '上游未返回详情'}",
            status_code=status.HTTP_502_BAD_GATEWAY,
            reason="upstream",
            upstream_code=code_text,
        )

    def _api_data(
        self,
        response: httpx.Response,
        *,
        stage: str,
        filename: str,
    ) -> dict[str, Any]:
        """校验 HTTP 状态与外层响应结构，返回 ``data`` 字典。"""
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            if response.status_code in {401, 403}:
                raise self._upstream_error(
                    "A0202" if response.status_code == 401 else "A0211",
                    "",
                    stage=stage,
                )
            if isinstance(payload, dict):
                raise self._upstream_error(
                    str(payload.get("code") or f"HTTP-{response.status_code}"),
                    str(payload.get("msg") or payload.get("message") or ""),
                    stage=stage,
                )
            raise MineruOnlineError(
                msg=f"{self.service_name} 请求失败（{stage}，HTTP {response.status_code}）：{filename}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE
                if response.status_code >= 500
                else status.HTTP_502_BAD_GATEWAY,
                reason="upstream",
            )
        if not isinstance(payload, dict):
            raise MineruOnlineError(
                msg=f"{self.service_name} 响应格式非法（{stage}）：{filename}",
                reason="result",
            )
        raw_code = payload.get("code")
        if raw_code not in (0, "0", None):
            raise self._upstream_error(
                str(raw_code),
                str(payload.get("msg") or payload.get("message") or ""),
                stage=stage,
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise MineruOnlineError(
                msg=f"{self.service_name} 响应缺少 data（{stage}）：{filename}",
                reason="result",
            )
        return data

    def _submit_file(
        self,
        client: httpx.Client,
        target: Path,
        *,
        started: float,
    ) -> tuple[str, str]:
        """申请上传地址并返回 ``(batch_id, upload_url)``。"""
        file_entry: dict[str, Any] = {"name": target.name, "is_ocr": bool(self.config.is_ocr)}
        payload: dict[str, Any] = {
            "files": [file_entry],
            "model_version": self.config.model,
        }
        if self.config.language:
            payload["language"] = self.config.language
        response = self._request(
            client,
            "POST",
            f"{self.config.base_url}/file-urls/batch",
            started=started,
            stage="申请上传地址",
            filename=target.name,
            headers=self._auth_headers(),
            json_body=payload,
        )
        data = self._api_data(response, stage="申请上传地址", filename=target.name)
        batch_id = str(data.get("batch_id") or "").strip()
        urls = data.get("file_urls")
        upload_url = str(urls[0]).strip() if isinstance(urls, list) and urls else ""
        if not batch_id or not upload_url:
            raise MineruOnlineError(
                msg=f"{self.service_name} 响应缺少 batch_id 或 file_urls：{target.name}",
                reason="result",
            )
        return batch_id, upload_url

    def _upload_file(
        self,
        client: httpx.Client,
        upload_url: str,
        target: Path,
        *,
        started: float,
    ) -> None:
        """把文件字节上传到预签名地址；此请求刻意不带 Authorization。"""
        with target.open("rb") as handle:
            response = self._request(
                client,
                "PUT",
                upload_url,
                started=started,
                stage="上传文件",
                filename=target.name,
                content=handle,
            )
        if not 200 <= response.status_code < 300:
            raise MineruOnlineError(
                msg=f"{self.service_name} 文件上传失败（HTTP {response.status_code}）：{target.name}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                reason="upload",
            )

    def _poll_batch(
        self,
        client: httpx.Client,
        batch_id: str,
        *,
        started: float,
        filename: str,
    ) -> tuple[str, int]:
        """轮询批次结果，返回 ``(full_zip_url, total_pages)``。"""
        poll_url = f"{self.config.base_url}/extract-results/batch/{batch_id}"
        while True:
            response = self._request(
                client,
                "GET",
                poll_url,
                started=started,
                stage="查询解析结果",
                filename=filename,
                headers=self._auth_headers(),
            )
            data = self._api_data(response, stage="查询解析结果", filename=filename)
            results = data.get("extract_result")
            if not isinstance(results, list) or not results:
                raise MineruOnlineError(
                    msg=f"{self.service_name} 响应缺少 extract_result：{filename}",
                    reason="result",
                )
            picked: dict[str, Any] | None = None
            for item in results:
                if isinstance(item, dict) and str(item.get("file_name") or "") == filename:
                    picked = item
                    break
            if picked is None:
                first = results[0]
                if not isinstance(first, dict):
                    raise MineruOnlineError(
                        msg=f"{self.service_name} 响应 extract_result 格式非法：{filename}",
                        reason="result",
                    )
                picked = first
            state = str(picked.get("state") or "").strip().lower()
            if state == "done":
                zip_url = str(picked.get("full_zip_url") or "").strip()
                if not zip_url:
                    raise MineruOnlineError(
                        msg=f"{self.service_name} 完成响应缺少 full_zip_url：{filename}",
                        reason="result",
                    )
                progress = picked.get("extract_progress")
                total_pages = 0
                if isinstance(progress, dict):
                    try:
                        total_pages = max(0, int(progress.get("total_pages") or 0))
                    except (TypeError, ValueError):
                        total_pages = 0
                return zip_url, total_pages
            if state == "failed":
                detail = _safe_message(picked.get("err_msg") or "上游未返回失败原因")
                raise MineruOnlineError(
                    msg=f"{self.service_name} 解析失败（{filename}）：{detail}",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    reason="parse_failed",
                )
            if state not in _PENDING_STATES:
                raise MineruOnlineError(
                    msg=f"{self.service_name} 返回未知任务状态（{state or '空'}）：{filename}",
                    reason="result",
                )
            remaining = self._remaining(started, filename)
            sleep_seconds = min(self.poll_interval, remaining)
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)

    def _download_zip(
        self,
        client: httpx.Client,
        zip_url: str,
        *,
        started: float,
        filename: str,
    ) -> bytes:
        """下载结果 ZIP；此请求刻意不带 Authorization。"""
        parsed = urlsplit(zip_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise MineruOnlineError(
                msg=f"{self.service_name} 返回的结果包地址非法：{filename}",
                reason="result",
            )
        response = self._request(
            client,
            "GET",
            zip_url,
            started=started,
            stage="下载结果包",
            filename=filename,
            follow_redirects=True,
        )
        if not 200 <= response.status_code < 300:
            raise MineruOnlineError(
                msg=f"{self.service_name} 结果包下载失败（HTTP {response.status_code}）：{filename}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                reason="download",
            )
        return response.content

    def extract(self, source: str | Path) -> MineruOnlineResult:
        """同步解析单个本地文件（阻塞调用，须在解析线程池内执行）。

        Args:
            source: 本地文件路径。

        Returns:
            MineruOnlineResult: 规范化产物（Markdown、分页、内容列表、图片与 layout JSON）。

        Raises:
            MineruOnlineError: 配置非法、网络失败、上游失败、超时或结果包非法。
        """
        target = Path(source)
        filename = target.name
        _ensure_online_config(self.config, filename)
        if not target.is_file():
            raise MineruOnlineError(
                msg=f"{self.service_name} 无法解析：文件不存在 {target}",
                status_code=status.HTTP_400_BAD_REQUEST,
                reason="input",
            )
        started = time.perf_counter()
        timeout = httpx.Timeout(self._remaining(started, filename))
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        with _ONLINE_PARSE_GATE.slot(self.config.max_concurrency):
            with httpx.Client(**client_kwargs) as client:
                batch_id, upload_url = self._submit_file(client, target, started=started)
                self._upload_file(client, upload_url, target, started=started)
                zip_url, total_pages = self._poll_batch(
                    client, batch_id, started=started, filename=filename
                )
                zip_bytes = self._download_zip(
                    client, zip_url, started=started, filename=filename
                )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return _build_result(
            zip_bytes,
            filename=filename,
            batch_id=batch_id,
            total_pages=total_pages,
            elapsed_ms=elapsed_ms,
            config=self.config,
        )
