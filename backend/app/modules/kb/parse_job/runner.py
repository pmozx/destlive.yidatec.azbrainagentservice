"""解析任务的执行编排：一次执行的输入、跨步状态、步骤表与续跑起点。

为什么与解析能力分在两个文件：``pipeline.py`` 回答「一份文档怎么变成正文、切片、页图、
建议」，本模块回答「一次任务怎么按步骤跑、每步落什么台账、重跑从哪一步接」。两侧只共享
``pipeline`` 里的函数：``parse_and_chunk`` 必须经模块属性取用——测试会替换
``pipeline.parse_and_chunk``，值导入会让那次替换静默失效。

等价性约束（重构前是单个 260 行函数里的 7 个 ``if STEP_X in todo:`` 块）：

1. **顺序**：派发用 ``steps[index:]`` 这个有序切片，不用 ``set``。``PARSE_STEPS`` 里
   ``faq`` / ``chunk`` 相邻且互斥，所以任一资源类型下它的先后都恰好等于原来的 if 块先后。
2. **warnings 是累加器**：preprocess → extract → chunk → pages 依次追加，告警顺序是产物
   的一部分，不能改成并行或重排。
3. **skip 只作用于本步**：``tracker.skip()`` 之后本步不再做事，后续步骤照跑；所以
   「预处理没跑」必须让 pages 步自己看见 ``state.preprocessed is None`` 再 skip 一次。
4. **进度只由 ``_track_step`` 与 FAQ 分段回调推进**：失败路径不推进——那一步并没有完成；
   分段抽取期间按已完成段数在 artifacts..faq 之间插值（长文档要跑满每段模型调用）。
"""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import status

from app.config.setting import settings
from app.core.agents import SCENE_PARSE_FAQ, SCENE_PARSE_SUGGEST, get_agent_runtime, ignore_model_key
from app.core.clients.s3 import get_s3_client
from app.core.document import PreprocessedDocument
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.rag import ChunkedDocument, chunk_params, split_text
from app.core.rag.page_render import extract_page_map
from app.core.rag.parsers import ParsedDocument

from ..parse_result.preview import preview_available
from . import faq_extract, pipeline
from .artifacts import (
    archive_document,
    archive_normalized,
    artifacts_available,
    load_normalized,
)
from .page_marks import mark_pages
from .step import (
    PARSE_STEPS,
    STEP_ARTIFACTS,
    STEP_CHUNK,
    STEP_EXTRACT,
    STEP_FAILED,
    STEP_FAQ,
    STEP_PAGES,
    STEP_PERSIST,
    STEP_PREPROCESS,
    STEP_PROGRESS,
    STEP_SKIPPED,
    STEP_SUCCEEDED,
    STEP_SUGGEST,
)


#: 无分页文档（txt / md / csv 等）的页码口径：没有版面块就没有页边界，统一记第 1 页
_NO_PAGINATION_WARNING = "该文档无分页信息，页码统一记为第 1 页。"


@dataclass(frozen=True)
class ParseRequest:
    """一次解析执行的全部输入。

    ``data`` 为空表示重跑：流水线按 ``object_key`` → ``file_url`` 自己取原件。
    ``failure_code`` / ``failure_message`` 没有默认值——它们要落库并由 ``#02`` 原样回传，
    取值属于调用方的词汇，领域层不预设。
    """

    job_id: str
    file_name: str
    data: bytes | None
    chunk_enabled: bool
    resource_type: str
    prompt_text: str | None
    model_key: str | None
    metadata: dict[str, Any]
    language: str
    failure_code: str
    failure_message: str
    attempt: int = 1
    from_step: str | None = None
    object_key: str | None = None
    file_url: str | None = None


@dataclass
class ParseState:
    """一次执行中跨步骤流转的状态。

    字段分两类，刻意放在一起：

    - **产物**（``text`` / ``page_map`` / ``warnings`` / ``chunks`` / ``pages`` /
      ``artifacts`` / ``suggested`` / ``suggested_doc_type``）：续跑时从台账 ``output``
      快照恢复，见 :meth:`from_snapshots`；
    - **本轮中间对象**（``source`` / ``preprocessed`` / ``document`` / ``chunked``）：
      不落快照——``_resume_point`` 强制 preprocess / extract / artifacts 同轮，它们要么
      在本次执行里造出来，要么对应步骤根本不在本轮。

    ``restored_preprocess`` 是上一轮 preprocess 的快照原文，只给 pages 步取归一化 PDF 的
    对象键用（那份二进制不可能进 JSONB 快照）。
    """

    request: ParseRequest
    text: str = ""
    page_map: list[tuple[str, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    chunks: list[dict[str, Any]] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, Any] | None = None
    suggested: dict[str, Any] | None = None
    suggested_doc_type: str | None = None
    source: bytes | None = None
    preprocessed: PreprocessedDocument | None = None
    document: ParsedDocument | None = None
    chunked: ChunkedDocument | None = None
    restored_preprocess: dict[str, Any] = field(default_factory=dict)
    faq_resume: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_snapshots(
        cls, request: ParseRequest, outputs: dict[str, dict[str, Any]]
    ) -> "ParseState":
        """按台账快照恢复续跑起点之前的产物。

        缺快照的步骤不会出现在这里——``_resume_point`` 已经把起点退到「前序快照齐全」
        的位置，所以本方法只负责把「有的那些」摊回字段。

        Args:
            request: 本次执行的输入，用来定 ``faq`` / ``chunk`` 二者取一。
            outputs: ``{step: output}``，即各步骤上一轮的 ``output`` 快照。

        Returns:
            ParseState: 已恢复产物、尚未执行任何步骤的状态。
        """
        chunk_step = STEP_FAQ if request.resource_type == "faq" else STEP_CHUNK
        restored_extract = outputs.get(STEP_EXTRACT) or {}
        restored_chunks = outputs.get(chunk_step) or {}
        state = cls(
            request=request,
            text=str(restored_extract.get("text") or ""),
            page_map=[
                (str(key), int(page))
                for key, page in restored_extract.get("page_map") or []
            ],
            warnings=list(restored_extract.get("warnings") or []),
            chunks=list(restored_chunks.get("chunks") or []),
            pages=list((outputs.get(STEP_PAGES) or {}).get("pages") or []),
            artifacts=dict((outputs.get(STEP_ARTIFACTS) or {}).get("artifacts") or {})
            or None,
            suggested=(outputs.get(STEP_SUGGEST) or {}).get("suggested"),
            suggested_doc_type=(outputs.get(STEP_SUGGEST) or {}).get("doc_type"),
            source=request.data,
            restored_preprocess=outputs.get(STEP_PREPROCESS) or {},
        )
        # 切块步骤可能带来自己的告警（FAQ 跳条数、正文超长截断），接在解析告警之后
        state.warnings.extend(restored_chunks.get("warnings") or [])
        return state


class _StepTracker:
    """一步的执行句柄：``record`` 补 detail/output，``skip`` / ``degrade`` 说明没跑成的原因。

    ``skip`` 是本步无需执行（非 PDF、对象存储未启用）；``degrade`` 是试过但失败，
    且这一步不致命——两者都不抛，区别只在台账状态（skipped / failed）。
    """

    def __init__(self, step: str) -> None:
        self.step = step
        self._detail: dict[str, Any] = {}
        self._output: dict[str, Any] | None = None
        self._skip_reason: str | None = None
        self._fail_reason: str | None = None

    def record(
        self,
        *,
        detail: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
    ) -> None:
        """补本步台账的明细与续跑快照。

        Args:
            detail: 台账投影里的明细字段；多次调用会合并。
            output: 续跑快照；``None`` 表示本步没有可恢复的产物。
        """
        if detail:
            self._detail.update(detail)
        if output is not None:
            self._output = output

    def skip(self, reason: str) -> None:
        """标记本步无需执行。

        Args:
            reason: 落进台账的跳过原因。
        """
        self._skip_reason = reason

    def degrade(self, reason: str) -> None:
        """标记本步试过但失败，且不致命。

        Args:
            reason: 落进台账的降级原因。
        """
        self._fail_reason = reason

    def outcome(self) -> tuple[str, str | None]:
        """本步的终态与原因（失败优先于跳过）。"""
        if self._fail_reason:
            return STEP_FAILED, self._fail_reason
        if self._skip_reason:
            return STEP_SKIPPED, self._skip_reason
        return STEP_SUCCEEDED, None

    def payload(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """本步的台账明细与续跑快照。"""
        return self._detail, self._output


def _error_code(exc: BaseException, step: str) -> str:
    """步骤失败码：``<STEP>_<异常类型>``，页面按它就能看出是哪一步、哪类问题。"""
    kind = "Timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
    return f"{step.upper()}_{kind}"[:64]


def _error_message(exc: BaseException) -> str:
    """失败原因：业务异常本身就是给用户看的话术，其它异常带上类型名帮助定位。"""
    if isinstance(exc, CustomException):
        return exc.msg
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


@asynccontextmanager
async def _track_step(request: ParseRequest, step: str) -> AsyncIterator[_StepTracker]:
    """跑一步并落台账：成功推进进度，失败写原因后原样抛出。

    为什么用上下文管理器而不是逐步 try/except：失败原因必须「一定」落到台账上
    （页面要能说清哪一步为什么失败），靠调用方自觉写必定有漏网的那一条。
    """
    tracker = _StepTracker(step)
    step_id = await pipeline.STEP_SERVICE.start(
        job_id=request.job_id, attempt=request.attempt, step=step
    )
    try:
        yield tracker
    except Exception as exc:
        # 失败也要落快照：FAQ 分段抽取的「已完成段」全在这里，重跑只补缺段
        detail, output = tracker.payload()
        await pipeline.STEP_SERVICE.finish(
            step_id,
            status=STEP_FAILED,
            detail=detail,
            output=output,
            error_code=_error_code(exc, step),
            error_message=_error_message(exc),
        )
        raise
    detail, output = tracker.payload()
    status_name, reason = tracker.outcome()
    await pipeline.STEP_SERVICE.finish(
        step_id, status=status_name, detail=detail, output=output, error_message=reason
    )
    await pipeline.PARSE_JOB_SERVICE.update_progress(
        request.job_id, STEP_PROGRESS[step], attempt=request.attempt
    )


def _steps_for(resource_type: str) -> tuple[str, ...]:
    """该资源类型实际要走的步骤：``faq`` 与 ``chunk`` 互斥，其余相同。"""
    excluded = STEP_CHUNK if resource_type == "faq" else STEP_FAQ
    return tuple(step for step in PARSE_STEPS if step != excluded)


async def _resume_point(
    request: ParseRequest, steps: tuple[str, ...]
) -> tuple[int, dict[str, dict[str, Any]]]:
    """确定续跑起点与其前序步骤的产物快照，返回 ``(起点下标, 快照表)``。

    起点默认取上一轮第一处 failed/running 的步骤；再往前回退到「前序步骤在上一轮
    全部成功」的位置——缺一份快照就只能从那一步重算，这是断点续跑的边界。
    """
    step = request.from_step if request.from_step in steps else None
    if step is None and request.attempt > 1:
        step = await pipeline.STEP_SERVICE.first_unfinished(
            request.job_id, attempt=request.attempt - 1
        )
    if step not in steps:
        return 0, {}
    index = steps.index(step)
    if steps[index] in (STEP_PREPROCESS, STEP_EXTRACT, STEP_ARTIFACTS):
        # 这三步必须同轮：preprocess 产出的归一化字节不进台账（JSONB 放不下二进制），
        # extract 吃的就是那份字节；artifacts 吃的是解析器给的对象（图片字节 / 版面 JSON），
        # 事后再取不回来。一次转换是秒级成本，远低于把二进制落库的复杂度。
        # chunk 不在此列：它只需要正文与页码快照，换切块口径时可以只重切片、不重新解析。
        index = 0
    while index > 0:
        ready, outputs = await pipeline.STEP_SERVICE.completed_before(
            request.job_id, attempt=request.attempt, steps=list(steps[:index])
        )
        if ready:
            return index, outputs
        index -= 1
    return 0, {}


async def _load_source(request: ParseRequest) -> bytes:
    """续跑时重新取原件：先取对象存储里的原件，再退回契约给的 ``file_url``。

    两者都取不到就不续跑——不能退化成「拿空文档解析」把产物写坏，
    失败原因会落在 extract 步骤上，页面能直接看到该重传原件。
    """
    if request.object_key and settings.S3_ENABLE:
        try:
            # boto3 是同步客户端，放线程里跑，避免拖住事件循环
            return await asyncio.to_thread(
                get_s3_client().download_bytes, request.object_key
            )
        except Exception as exc:  # noqa: BLE001 对象存储不可用时退回 file_url
            logger.warning(
                "续跑读取原件失败（object_key={}）：{}", request.object_key, exc
            )
    if request.file_url:
        return await pipeline.fetch_file(request.file_url)
    raise CustomException(
        msg="续跑失败：原件不在对象存储，任务也没有 file_url 可用于重新下载。",
        status_code=status.HTTP_400_BAD_REQUEST,
    )


async def _step_preprocess(state: ParseState) -> None:
    """预处理：类型嗅探 + Office 转 PDF / 文本编码归一，产出解析器要吃的字节。"""
    request = state.request
    async with _track_step(request, STEP_PREPROCESS) as tracker:
        if not settings.PREPROCESS_ENABLE:
            tracker.skip("文档预处理未启用（PREPROCESS_ENABLE=false）。")
            return
        if state.source is None:
            state.source = await _load_source(request)
        preprocessed = await asyncio.to_thread(
            pipeline.PREPROCESSOR.process, request.file_name, state.source
        )
        state.preprocessed = preprocessed
        state.warnings.extend(preprocessed.warnings)
        detail: dict[str, Any] = {
            "kind": str(preprocessed.kind),
            "converted": preprocessed.converted,
            "engine": preprocessed.engine,
            "input_bytes": len(state.source),
            "output_bytes": len(preprocessed.data),
            "elapsed_ms": preprocessed.elapsed_ms,
            "warnings": list(preprocessed.warnings),
        }
        for key in ("pages", "family", "source_suffix", "conversion_ms"):
            value = preprocessed.meta.get(key)
            if value not in (None, ""):
                detail[key] = value
        snapshot: dict[str, Any] = {
            "kind": str(preprocessed.kind),
            "converted": preprocessed.converted,
            "name": preprocessed.name,
            "warnings": list(preprocessed.warnings),
        }
        if (
            preprocessed.is_pdf
            and settings.PREPROCESS_KEEP_ARTIFACT
            and artifacts_available()
        ):
            try:
                captured = await asyncio.to_thread(
                    archive_normalized,
                    request.job_id,
                    preprocessed.data,
                    attempt=request.attempt,
                )
            except Exception as exc:  # noqa: BLE001 归档只是排查/续跑快照，失败不影响解析
                logger.warning(
                    "归一化 PDF 归档失败（job_id={}）：{}", request.job_id, exc
                )
            else:
                snapshot["object_key"] = captured["object_key"]
                detail["normalized_bytes"] = captured["size"]
        tracker.record(detail=detail, output=snapshot)


def _page_total(page_map: Sequence[tuple[str, int]]) -> int:
    """页码映射覆盖的总页数（``max(页号) + 1``，从 0 起编号；空映射为 0）。

    不能取 ``len(page_map)``：映射是**版面块**到页号的投影，一页多块时块数远多于页数。
    页数只用于两处口径——单任务规模闸门与 FAQ 的页号上界——两处必须同源。
    """
    return max((page for _, page in page_map), default=-1) + 1


async def _step_extract(state: ParseState) -> None:
    """解析：优先吃预处理给的归一化字节，产出正文、页码映射与告警。"""
    request = state.request
    async with _track_step(request, STEP_EXTRACT) as tracker:
        if state.source is None:
            state.source = await _load_source(request)
        preprocessed = state.preprocessed
        parse_name = (
            preprocessed.name if preprocessed is not None else request.file_name
        )
        parse_data = preprocessed.data if preprocessed is not None else state.source
        # 走 pipeline 模块属性：测试会替换 pipeline.parse_and_chunk
        chunked = await pipeline.parse_and_chunk(Path(parse_name), data=parse_data)
        state.chunked = chunked
        state.document = chunked.document
        text = state.document.text.strip()
        if not text:
            raise CustomException(
                msg="文档解析后无有效内容。", status_code=status.HTTP_400_BAD_REQUEST
            )
        page_map = list(state.document.page_map)
        page_map_source = "mineru" if page_map else ""
        # MinerU flash 模式不返回版面块，页图/目录会因缺页码而无法联动：
        # 归一化 PDF 就在手里，按页抽文本兜底，分片仍能回填 page_from/page_to。
        if not page_map and preprocessed is not None and preprocessed.is_pdf:
            try:
                page_map = await asyncio.to_thread(extract_page_map, preprocessed.data)
            except Exception as exc:  # noqa: BLE001 页码只是辅助定位，失败不影响解析
                logger.warning(
                    "PDF 页文本提取失败（job_id={}）：{}", request.job_id, exc
                )
            else:
                page_map_source = "pdf-text" if page_map else ""
        state.page_map = page_map
        # 单任务规模闸门：页数与正文长度解析完才知道，超限让任务 failed 并写清拆分建议
        # （不截断——截断后的产物会被当成完整内容入库）
        page_total = _page_total(page_map)
        limit_error = pipeline.document_limit_error(pages=page_total, chars=len(text))
        if limit_error:
            raise CustomException(
                msg=limit_error, status_code=status.HTTP_400_BAD_REQUEST
            )
        # 页标记：把「这一页从哪开始」变成正文里的事实，切片与 FAQ 都只数标记，
        # 不再拿正文回版面块做逐字反查（跨语种必落空）。标记进入 extract 快照，
        # 续跑只重切片时也能直接读出页码。
        marked_text, mark_warnings = mark_pages(text, page_map)
        if not page_map:
            mark_warnings = [_NO_PAGINATION_WARNING]
        state.text = marked_text
        # preprocess 的告警（转换回退 / 编码归一）必须保留，不能在这里覆盖掉
        if len(text) < 20:
            state.warnings.append("解析内容过短，请人工确认解析质量。")
        state.warnings.extend(mark_warnings)
        tracker.record(
            detail={
                "parser": str(state.document.meta.get("parser") or ""),
                "pages": int(state.document.meta.get("pages") or 0),
                "chars": len(text),
                "images": len(state.document.images),
                "section_chunks": len(chunked.chunks),
                "page_map_source": page_map_source,
            },
            output={
                "text": marked_text,
                "page_map": [[key, page] for key, page in page_map],
                "warnings": state.warnings,
                "meta": dict(state.document.meta),
            },
        )


async def _step_artifacts(state: ParseState) -> None:
    """归档 MinerU 产物（md / 版面 JSON / 图片）到对象存储。

    ``document is None`` 那一支按现行 ``_resume_point`` 规则不可达——artifacts 进本轮
    就意味着起点被强制回 0（preprocess / extract / artifacts 必须同轮），而 extract 没有
    skip 分支。保留它是那条硬规则变更时的保护，不是没人走的死代码。
    """
    request = state.request
    async with _track_step(request, STEP_ARTIFACTS) as tracker:
        if not artifacts_available():
            tracker.skip("对象存储未启用（S3_ENABLE=false），解析产物未归档。")
        elif state.document is None:
            tracker.skip("本次执行未重新解析，图片字节不可得，跳过归档。")
        else:
            # boto3 上传是同步阻塞调用，放线程里跑，避免拖住事件循环
            captured = await asyncio.to_thread(
                archive_document, request.job_id, state.document
            )
            state.artifacts = captured
            tracker.record(
                detail={"markdown": True, "images": captured["image_count"]},
                output={"artifacts": captured},
            )


async def _segment_progress(request: ParseRequest, done: int, total: int) -> None:
    """分段抽取的进度回调：按已完成段数在 artifacts..faq 之间线性插值。

    长文档每段都要等一次模型返回；不推进的话页面会一直停在 artifacts 的 45%。
    """
    if total <= 0:
        return
    floor = STEP_PROGRESS[STEP_ARTIFACTS]
    ceiling = STEP_PROGRESS[STEP_FAQ]
    await pipeline.PARSE_JOB_SERVICE.update_progress(
        request.job_id, floor + (ceiling - floor) * done // total, attempt=request.attempt
    )


async def _step_faq(state: ParseState) -> None:
    """FAQ 提取：分段调模型 → 合并去重；中途失败把已完成段写进续跑快照。

    长文档一次喂不完模型：编排层按页边界切段，这里只负责把「要调谁、进度往哪推、
    失败了留什么」接上。已完成段落在 ``state.faq_resume`` 里，重跑只补缺段。
    """
    request = state.request
    async with _track_step(request, STEP_FAQ) as tracker:
        if not request.prompt_text:
            raise CustomException(
                msg="FAQ 解析缺少 prompt_text。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        assets = await get_agent_runtime().scene(SCENE_PARSE_FAQ)
        # 页号上界来自页码映射覆盖的页数；模板 v2 的 {{page_count}} 与 v1 的 {{language}}
        # 都按本轮重渲染
        page_count = _page_total(state.page_map)
        bone = assets.template.render(
            {"language": request.language, "page_count": max(page_count, 1)}
        )
        # 模型只来自场景行：契约 model_key 已废弃，取值不参与选型（ADR-0009）
        profile = assets.profile
        sink = faq_extract.FaqExtractionSink.from_snapshot(state.faq_resume)
        try:
            chunks, faq_warnings = await faq_extract.extract_faq(
                state.text,
                prompt_text=request.prompt_text,
                bone=bone,
                profile=profile,
                language=request.language,
                page_count=page_count,
                sink=sink,
                on_progress=partial(_segment_progress, request),
            )
        except Exception:
            # 已完成段必须留下：否则一次上游抖动会让整份文档从头再调一遍模型
            tracker.record(output=sink.snapshot())
            raise
        state.chunks = chunks
        state.warnings.extend(faq_warnings)
        tracker.record(
            detail={
                "chunks": len(chunks),
                "segments": sink.total_segments,
                "template": assets.label,
            },
            output={
                "chunks": chunks,
                "warnings": state.warnings,
                "done_segments": sink.total_segments,
            },
        )


async def _step_chunk(state: ParseState) -> None:
    """文档切片：始终按「带页标记的正文」现切，切片与页码一次算清。

    不再复用 extract 步切好的 ``state.chunked.chunks``：那些分片来自未标记正文，
    页码读不出来。重切一次是毫秒级成本，换来「首次解析与只重切片走同一条路径」。
    """
    request = state.request
    params = chunk_params(request.resource_type)
    async with _track_step(request, STEP_CHUNK) as tracker:
        if not state.text:
            raise CustomException(
                msg="续跑缺少解析快照，请从「解析」步骤重跑。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        pieces = await asyncio.to_thread(
            split_text,
            state.text,
            chunk_size=params.size,
            overlap=params.overlap,
            min_chars=params.min_chars,
        )
        chunks = pipeline.build_result_chunks(pieces, enabled=request.chunk_enabled)
        if request.chunk_enabled and not chunks:
            raise CustomException(
                msg="文档解析后未生成有效切片。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        state.chunks = chunks
        tracker.record(
            detail={"chunks": len(chunks)},
            output={"chunks": chunks, "warnings": state.warnings},
        )


async def _step_pages(state: ParseState) -> None:
    """渲染 PDF 页图并上传对象存储；失败只降级成告警，不影响任务成功。"""
    request = state.request
    async with _track_step(request, STEP_PAGES) as tracker:
        if not preview_available():
            tracker.skip("未开启页图能力（PARSE_PREVIEW_ENABLE/S3_ENABLE）。")
            return
        content: bytes | None = None
        preprocessed = state.preprocessed
        if preprocessed is not None and preprocessed.is_pdf:
            content = preprocessed.data
        elif preprocessed is None and Path(request.file_name).suffix.lower() == ".pdf":
            content = (
                state.source
                if state.source is not None
                else await _load_source(request)
            )
        elif preprocessed is None:
            # 续跑：preprocess 未重跑，但上一轮转换成功时留了归一化 PDF 快照
            stored_key = str(state.restored_preprocess.get("object_key") or "")
            if stored_key and artifacts_available():
                try:
                    content = await asyncio.to_thread(load_normalized, stored_key)
                except Exception as exc:  # noqa: BLE001 页图只是预览，读不到就跳过
                    logger.warning(
                        "归一化 PDF 读取失败（job_id={} key={}）：{}",
                        request.job_id,
                        stored_key,
                        exc,
                    )
        if content is None:
            tracker.skip("没有可渲染的 PDF（非 PDF、转换已关闭或归一化快照不可用）。")
            return
        pages, page_warnings, page_error = await pipeline.build_pages(
            request.job_id, content
        )
        state.pages = pages
        state.warnings.extend(page_warnings)
        if page_error:
            tracker.degrade(page_error)
        else:
            tracker.record(detail={"pages": len(pages)}, output={"pages": pages})


async def _step_suggest(state: ParseState) -> None:
    """建议元数据：页面已填值优先，其次模型建议，失败回落规则；不影响任务成功。"""
    request = state.request
    async with _track_step(request, STEP_SUGGEST) as tracker:
        label = "rule"
        suggest_warnings: list[str] = []
        try:
            assets = await get_agent_runtime().scene(SCENE_PARSE_SUGGEST)
            profile = assets.profile
            suggested, doc_type, suggest_warnings = await pipeline.suggest_metadata(
                request.metadata,
                state.text,
                request.file_name,
                bone=assets.template.render({"language": request.language}),
                profile=profile,
            )
            label = assets.label
        except Exception as exc:  # noqa: BLE001 建议元数据只降级：整步从不失败
            logger.warning("建议元数据场景不可用，回落规则推导：{}", exc)
            suggested, doc_type = pipeline.build_suggested(request.metadata, state.text, request.file_name)
            suggest_warnings = ["AI 建议元数据不可用，已按规则推导。"]
        state.suggested = suggested
        state.suggested_doc_type = doc_type
        state.warnings.extend(suggest_warnings)
        tracker.record(
            detail={"title": str((suggested or {}).get("title") or ""), "template": label},
            output={"suggested": suggested, "doc_type": doc_type},
        )


async def _step_persist(state: ParseState) -> None:
    """写产物 + 终态：``attempt`` 对不上说明已被新执行接管，整份丢弃。"""
    request = state.request
    async with _track_step(request, STEP_PERSIST) as tracker:
        written = await pipeline.PARSE_JOB_SERVICE.complete(
            request.job_id,
            chunks=state.chunks,
            pages=state.pages,
            suggested=state.suggested,
            suggested_doc_type=state.suggested_doc_type,
            warnings=state.warnings,
            artifacts=state.artifacts,
            content_hash=hashlib.sha256(state.text.encode("utf-8")).hexdigest(),
            attempt=request.attempt,
        )
        if not written:
            raise CustomException(
                msg="本次执行已被新的执行接管，产物未落库。",
                status_code=status.HTTP_409_CONFLICT,
            )
        tracker.record(detail={"chunks": len(state.chunks), "pages": len(state.pages)})


#: 步骤名 → 执行体。键的顺序不重要：派发按 ``steps[index:]`` 走，不按这张表遍历。
_STEP_HANDLERS: dict[str, Callable[[ParseState], Awaitable[None]]] = {
    STEP_PREPROCESS: _step_preprocess,
    STEP_EXTRACT: _step_extract,
    STEP_ARTIFACTS: _step_artifacts,
    STEP_FAQ: _step_faq,
    STEP_CHUNK: _step_chunk,
    STEP_PAGES: _step_pages,
    STEP_SUGGEST: _step_suggest,
    STEP_PERSIST: _step_persist,
}


async def run_parse_job(request: ParseRequest) -> None:
    """后台流水线入口：算续跑起点 → 恢复快照 → 按步骤表逐条执行 → 失败转 ``failed``。

    Args:
        request: 一次执行的全部输入。``attempt`` / ``from_step`` 决定断点续跑的起点；
            ``data`` 为空时流水线按 ``object_key`` → ``file_url`` 自己取原件。
    """
    ignore_model_key(request.model_key, surface="解析受理（#01 / 管理端上传）")
    steps = _steps_for(request.resource_type)
    index, outputs = await _resume_point(request, steps)
    await pipeline.PARSE_JOB_SERVICE.mark_running(
        request.job_id, attempt=request.attempt
    )
    try:
        # 快照恢复放在 try 内：脏快照与步骤失败一样，都该落成任务 failed 而不是飘进后台日志
        state = ParseState.from_snapshots(request, outputs)
        if steps[index] == STEP_FAQ:
            # 从 FAQ 步续跑时把上一轮已完成的段找回来：分段抽取的失败必须只补缺段
            state.faq_resume = await pipeline.STEP_SERVICE.last_output(
                request.job_id, step=STEP_FAQ, attempt=request.attempt
            )
        for step_name in steps[index:]:
            await _STEP_HANDLERS[step_name](state)
    except Exception as exc:
        message = (
            exc.msg if isinstance(exc, CustomException) else request.failure_message
        )
        logger.exception("解析任务失败（job_id={}）：{}", request.job_id, exc)
        await pipeline.PARSE_JOB_SERVICE.fail(
            request.job_id,
            error_code=request.failure_code,
            error_message=message,
            attempt=request.attempt,
        )
