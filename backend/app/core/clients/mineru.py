"""MinerU 私有化解析客户端（官方 mineru SDK 门面）：提交 → 上传 → 轮询 → 下载结果包。

设计要点：
1. 只连私有化部署的 V1 API（官方 ``mineru.parser.MinerUApiParser``，``/v1/tasks`` 协议）；
   启用时必须配置 ``MINERU_BASE_URL``，配置校验会拒绝空地址与 ``mineru.net`` 公网 SaaS；
2. 同步门面 + 线程池执行：调用方在独立解析线程里阻塞等待，内部用官方异步入口
   ``parse_async(cancel_on_cancel=True)`` 驱动，从而在统一超时后联动取消远端任务；
3. 官方 SDK 不暴露任务 ID，异常类型 ``_V1APIError`` 也是私有的；这里只通过
   ``code`` / ``stage`` 等属性映射成 502/503/504 可读报错，避免把私有类型泄漏给调用方；
4. 解析结果由官方 ``ParseResult.save()`` 物化图片，再从物化后的 typed ``ParseResult``
   读取页结构、渲染 ``content_list`` 与逐页 Markdown；``middle_json`` 原样保留给产物归档。
"""

import asyncio
import shutil
import tempfile
import threading
import time
from collections.abc import Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from fastapi import status

from app.config.setting import settings
from app.core.exceptions import CustomException
from app.core.logger import logger

_T = TypeVar("_T")

_TEXT_MEMBERS = frozenset({"markdown.md", "middle_json.json", "structured_content.json"})


@dataclass(frozen=True)
class MineruConfig:
    """单次客户端使用的私有化 MinerU 配置快照。"""

    base_url: str
    api_key: str
    tier: str
    ocr_mode: str
    timeout: float
    max_concurrency: int

    @classmethod
    def from_settings(cls) -> "MineruConfig":
        """从全局配置读取一次，构造不可变配置快照。

        Returns:
            MineruConfig: 已归一化（去空白、去尾部斜杠、并发至少为 1）的配置。
        """
        return cls(
            base_url=(settings.MINERU_BASE_URL or "").strip().rstrip("/"),
            api_key=(settings.MINERU_API_KEY or "").strip(),
            tier=(settings.MINERU_TIER or "basic").strip(),
            ocr_mode=(settings.MINERU_OCR_MODE or "auto").strip(),
            timeout=float(settings.MINERU_TIMEOUT),
            max_concurrency=max(1, int(settings.MINERU_MAX_CONCURRENCY or 1)),
        )


@dataclass(frozen=True)
class MineruPage:
    """规范化单页解析结果：``page_no`` 从 1 起，``markdown`` 为该页正文（空页为空串）。"""

    page_no: int
    markdown: str


@dataclass(frozen=True)
class MineruImage:
    """解析产物中的内嵌图片（Markdown 以 ``images/{name}`` 引用）。"""

    name: str
    data: bytes


@dataclass(frozen=True)
class MineruDocument:
    """MinerU 解析产物：正文、规范分页、版面块、图片与原始 Middle JSON。

    4.x 的 ``default`` 结果包在任意档位（含 flash）都包含 ``middle_json``、``images/``；
    ``middle_json`` 是官方协议真源，原样保留用于归档与重渲染；``pages`` 由官方
    ``RenderMode.DEFAULT`` 逐页渲染，保留了空页且已隐藏页眉/页脚/页码等辅助块。
    """

    markdown: str
    pages: tuple[MineruPage, ...]
    content_list: list[dict[str, Any]]
    images: tuple[MineruImage, ...]
    page_count: int
    filename: str
    task_id: str
    mode: str
    model: str
    elapsed_ms: int
    middle_json: dict[str, Any]


class _CollectingWriter:
    """把 ``ParseResult.save()`` 写出的结果包收进内存，供客户端一次性转换。"""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def write(self, path: str, data: bytes) -> None:
        """收集单个成员文件。

        Args:
            path: 结果包内相对路径。
            data: 文件字节。
        """
        self.files[path] = data

    def write_string(self, path: str, data: str) -> None:
        """收集文本成员文件（``ParseResult.save`` 调用的约定入口）。

        Args:
            path: 结果包内相对路径。
            data: 文本内容。
        """
        self.files[path] = data.encode("utf-8")


class _ProcessParseGate:
    """进程级解析并发闸门：按并发上限惰性创建信号量，配置变化时重建。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._semaphore: threading.BoundedSemaphore | None = None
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
                self._semaphore = threading.BoundedSemaphore(normalized)
                self._limit = normalized
            semaphore = self._semaphore
        with semaphore:
            yield


_PARSE_GATE = _ProcessParseGate()


def mineru_sdk_available() -> bool:
    """SDK 是否可用（只查包是否安装，不发网络请求）。"""
    try:
        from mineru.parser import MinerUApiParser  # noqa: F401
    except ImportError:
        return False
    return True


def _run_coroutine(coro: Coroutine[Any, Any, _T]) -> _T:
    """执行协程；调用线程已有事件循环时改投专用线程，避免 ``asyncio.run`` 嵌套报错。

    Args:
        coro: 待执行协程。

    Returns:
        _T: 协程返回值。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _ensure_private_base_url(base_url: str) -> None:
    """校验私有化解析服务地址，拒绝空值、非法 scheme 与 mineru.net 公网域名。

    Args:
        base_url: 配置的 MinerU 服务根地址。

    Raises:
        CustomException: 地址不可用或指向公网 SaaS 时抛 503。
    """
    raw = (base_url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if not raw or parsed.scheme not in {"http", "https"} or not host:
        raise CustomException(
            msg="MinerU 解析未配置私有化服务地址：请设置 MINERU_BASE_URL（如 http://<解析机>:8000）",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if host == "mineru.net" or host.endswith(".mineru.net"):
        raise CustomException(
            msg="MinerU 解析仅允许私有化部署地址，禁止指向 mineru.net 公网 SaaS",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


def _canonical_pages(middle_json: Any) -> tuple[MineruPage, ...]:
    """用官方渲染器逐页产出 1 起计的分页 Markdown，空页保留。

    Args:
        middle_json: 物化后的 typed ``MiddleJson``。

    Returns:
        tuple[MineruPage, ...]: 按 ``page_idx`` 升序排列的分页正文。
    """
    from mineru.render import RenderMode, render_markdown

    indexed: list[tuple[int, Any]] = []
    for index, page in enumerate(middle_json.pages or []):
        raw_idx = getattr(page, "page_idx", index)
        try:
            page_idx = max(0, int(raw_idx))
        except (TypeError, ValueError):
            page_idx = index
        indexed.append((page_idx, page))
    indexed.sort(key=lambda item: item[0])
    pages: list[MineruPage] = []
    for page_idx, page in indexed:
        single = middle_json.model_copy(update={"pages": [page]})
        markdown = render_markdown(single, mode=RenderMode.DEFAULT).strip()
        pages.append(MineruPage(page_no=page_idx + 1, markdown=markdown))
    return tuple(pages)


class MineruClient:
    """MinerU 客户端；每次解析创建一个官方 parser 实例，内部复用同一配置快照。"""

    service_name = "MinerU 解析服务"

    def __init__(
        self,
        *,
        config: MineruConfig | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        tier: str | None = None,
        ocr_mode: str | None = None,
        timeout: float | None = None,
        max_concurrency: int | None = None,
    ) -> None:
        base = config or MineruConfig.from_settings()
        self.config = MineruConfig(
            base_url=((base_url if base_url is not None else base.base_url) or "").strip().rstrip("/"),
            api_key=(api_key if api_key is not None else (base.api_key or "")).strip(),
            tier=(tier if tier is not None else (base.tier or "basic")).strip(),
            ocr_mode=(ocr_mode if ocr_mode is not None else (base.ocr_mode or "auto")).strip(),
            timeout=float(timeout if timeout is not None else base.timeout),
            max_concurrency=max(
                1, int(max_concurrency if max_concurrency is not None else base.max_concurrency)
            ),
        )

    @property
    def base_url(self) -> str:
        """私有化服务根地址。"""
        return self.config.base_url

    @property
    def tier(self) -> str:
        """请求的解析档位。"""
        return self.config.tier

    @property
    def timeout(self) -> float:
        """单次解析总超时（秒）。"""
        return self.config.timeout

    # ── 内部辅助 ──────────────────────────────────────────────────────

    def _new_parser(self) -> Any:
        """构造官方 ``MinerUApiParser``；惰性导入，缺包时折算为 503 可读报错。

        Returns:
            Any: 官方 SDK parser 实例（第三方类型，内部只在私有方法间流动）。
        """
        try:
            from mineru.parser import MinerUApiParser
        except ImportError as exc:
            raise CustomException(
                msg="MinerU 解析不可用：未安装官方 mineru 包（在 backend 目录执行 uv sync）",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc
        return MinerUApiParser(
            api_url=self.config.base_url,
            api_key=self.config.api_key,
            tier=self.config.tier,
            ocr_mode=self.config.ocr_mode,
            include_images=True,
            # 由外层 asyncio.wait_for 统一控时，超时才能触发 cancel_on_cancel 的远端取消
            poll_timeout_seconds=None,
        )

    async def _parse_with_cancel(self, parser: Any, target: Path, durations: list[float]) -> Any:
        """以统一超时驱动官方异步入口，超时取消会联动远端任务取消。

        Args:
            parser: 官方 ``MinerUApiParser`` 实例。
            target: 已校验存在的本地文件路径。
            durations: 接收官方耗时回调（毫秒）的容器。

        Returns:
            Any: 官方 SDK 返回的 ``ParseResult``。
        """
        return await asyncio.wait_for(
            parser.parse_async(
                str(target),
                duration_callback=lambda elapsed: durations.append(float(elapsed)),
                cancel_on_cancel=True,
            ),
            timeout=float(self.config.timeout),
        )

    def _translate_error(self, exc: Exception, filename: str) -> CustomException:
        """把官方 SDK 异常折算成可读的 CustomException，保留超时/鉴权/档位/不可达语义。

        Args:
            exc: 官方 SDK 或网络层抛出的异常。
            filename: 当前解析文件名，用于报错定位。

        Returns:
            CustomException: 带合适 HTTP 状态码的业务异常。
        """
        code = str(getattr(exc, "code", "") or "").strip()
        message = str(getattr(exc, "message", "") or exc).strip()
        if isinstance(exc, TimeoutError) or code == "timeout" or getattr(exc, "timed_out", False):
            return CustomException(
                msg=f"{self.service_name} 解析超时（{self.config.timeout:g} 秒），已请求取消远端任务：{filename}",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            )
        if code == "invalid_api_key":
            return CustomException(
                msg=f"{self.service_name} 鉴权失败：请检查 MINERU_API_KEY 与服务端 --api-key 是否一致",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if code == "quality_tier_unavailable":
            return CustomException(
                msg=(
                    f"{self.service_name} 未提供档位「{self.config.tier}」："
                    "请检查服务端 --tier 开放上限（不会自动降档）"
                ),
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        stage = str(getattr(exc, "stage", "") or "").strip()
        if stage:
            attempts = int(getattr(exc, "attempts", 0) or 0)
            return CustomException(
                msg=f"{self.service_name} 服务不可达（阶段 {stage}，尝试 {attempts} 次）：{self.config.base_url}（{exc}）",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if code:
            return CustomException(
                msg=f"{self.service_name} 解析失败（{code}）：{message}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        if isinstance(exc, FileNotFoundError):
            return CustomException(
                msg=f"{self.service_name} 无法解析：文件不存在 {filename}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return CustomException(
            msg=f"{self.service_name} 调用异常（{type(exc).__name__}）：{exc}",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )

    def _to_document(self, result: Any, *, filename: str, elapsed_ms: int) -> MineruDocument:
        """把官方 ``ParseResult`` 转换为项目内 ``MineruDocument``。

        Args:
            result: 官方 SDK 返回的 ``ParseResult``。
            filename: 解析文件名。
            elapsed_ms: 解析耗时（毫秒）。

        Returns:
            MineruDocument: 含 Markdown、规范分页、content_list、图片与原始 Middle JSON 的产物。
        """
        writer = _CollectingWriter()
        try:
            result.save(writer)
        except Exception as exc:  # 官方结果包物化失败（缺图/结构异常）
            raise self._translate_error(exc, filename) from exc

        files = writer.files
        markdown = files.get("markdown.md", b"").decode("utf-8").strip()
        if not markdown:
            raise CustomException(
                msg=f"{self.service_name} 解析结果为空：{filename}（可能是扫描件未开 OCR 或文件损坏）",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        middle_text = files.get("middle_json.json", b"").decode("utf-8")
        if not middle_text:
            raise CustomException(
                msg=f"{self.service_name} 解析结果缺少 middle_json.json：{filename}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        try:
            from mineru.parser import ParseResult
            from mineru.render import RenderFormat, render

            materialized = ParseResult.from_json(middle_text)
            middle_json = materialized.to_dict()
            rendered = render(materialized.middle_json, RenderFormat.CONTENT_LIST)
            pages = _canonical_pages(materialized.middle_json)
        except Exception as exc:
            raise CustomException(
                msg=f"{self.service_name} 结果转换失败：{filename}（{type(exc).__name__}）：{exc}",
                status_code=status.HTTP_502_BAD_GATEWAY,
            ) from exc

        content_list = [item for item in rendered if isinstance(item, dict)]
        images = tuple(
            MineruImage(name=path, data=payload)
            for path, payload in sorted(files.items())
            if path not in _TEXT_MEMBERS
        )
        page_count = max((page.page_no for page in pages), default=0)
        if not page_count:
            page_count = max(
                (
                    item["page_idx"] + 1
                    for item in content_list
                    if isinstance(item.get("page_idx"), int) and item["page_idx"] >= 0
                ),
                default=0,
            )

        extensions = middle_json.get("extensions") if isinstance(middle_json.get("extensions"), dict) else {}
        mineru_ext = extensions.get("mineru") if isinstance(extensions.get("mineru"), dict) else {}
        actual_tier = str(mineru_ext.get("tier") or self.config.tier)
        metadata = middle_json.get("metadata") if isinstance(middle_json.get("metadata"), dict) else {}
        producer = metadata.get("producer") if isinstance(metadata.get("producer"), dict) else {}
        version = str(producer.get("version") or "").strip()
        model = f"mineru-{version}" if version else "mineru"

        return MineruDocument(
            markdown=markdown,
            pages=pages,
            content_list=content_list,
            images=images,
            page_count=page_count,
            filename=filename,
            task_id="",
            mode=actual_tier,
            model=model,
            elapsed_ms=elapsed_ms,
            middle_json=middle_json,
        )

    # ── 对外能力 ──────────────────────────────────────────────────────

    def extract(self, source: str | Path, *, data: bytes | None = None) -> MineruDocument:
        """同步解析单个本地文件或调用方持有的字节（须在解析线程池内执行）。

        Args:
            source: 文档路径；``data`` 不为空时只取文件名与后缀。
            data: 调用方已持有的字节；为空时直接读取 ``source``。

        Returns:
            MineruDocument: 解析产物（Markdown、规范分页、版面块、图片、原始 Middle JSON）。
        """
        target = Path(source)
        if data is None:
            return self._extract_file(target)

        tmp_dir = Path(tempfile.mkdtemp(prefix="sbp_mineru_"))
        try:
            # 保留原文件名：MinerU 依据后缀选模型，改名成 tmp.bin 会直接判为不支持的类型
            upload = tmp_dir / (target.name or f"document{target.suffix or '.pdf'}")
            upload.write_bytes(data)
            return self._extract_file(upload)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _extract_file(self, target: Path) -> MineruDocument:
        """提交单个已落盘的本地文件到私有化服务并收敛结果。

        Args:
            target: 本地文件路径。

        Returns:
            MineruDocument: 解析产物。
        """
        if not target.is_file():
            raise CustomException(
                msg=f"{self.service_name} 无法解析：文件不存在 {target}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        _ensure_private_base_url(self.config.base_url)

        parser = self._new_parser()
        started = time.perf_counter()
        durations: list[float] = []
        with _PARSE_GATE.slot(self.config.max_concurrency):
            try:
                result = _run_coroutine(self._parse_with_cancel(parser, target, durations))
            except CustomException:
                raise
            except Exception as exc:
                raise self._translate_error(exc, target.name) from exc

        elapsed_ms = int(durations[0]) if durations else int((time.perf_counter() - started) * 1000)
        document = self._to_document(result, filename=target.name, elapsed_ms=elapsed_ms)
        logger.info(
            "==== MinerU 解析完成（{}）：{} 页，{} 字，{} 图，档位 {}，模型 {}，耗时 {}ms ====",
            document.filename,
            document.page_count,
            len(document.markdown),
            len(document.images),
            document.mode,
            document.model,
            elapsed_ms,
        )
        return document
