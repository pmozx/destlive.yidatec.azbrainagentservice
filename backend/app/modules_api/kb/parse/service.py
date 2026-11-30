"""`/v1` 解析链路（#01 / #02）的接入层：请求投影 → 领域流水线 → 响应投影。

分工：
- 字段校验（必填 / FAQ 条件必填 / 枚举）在 ``schema.py``；
- 解析能力（类型白名单、容量上限、拉取、解析、切片/FAQ、页图、建议）在
  ``app.modules.kb.parse_job.pipeline``；执行编排（步骤顺序、台账、续跑起点）在
  ``app.modules.kb.parse_job.runner``；
- 任务状态机与落库在 ``app.modules.kb.parse_job.service``；
- 本层只剩三件事：请求投影（Pydantic → 领域入参）、领域异常 → 契约码、响应投影。

关键口径：
1. ``file_url`` 必须在校验期**同步拉完**再返回 202：超限要能回 413、类型不支持和地址不可读
   要能回 400，把文件留到后台任务再拉，调用方只会看到一个永远 queued 的任务；
2. 202 前必须先把任务行提交：FastAPI 的响应后置任务与依赖退出都在响应发出之后才执行，
   未提交的行后台读不到（POC 期踩过的坑）；
3. 解析失败属于**任务结果**：``#02`` 仍返回 HTTP 200 + ``error_code``，不能把异常抛给
   #01 的调用方（那时 202 早已返回）；
4. 受理段（校验 + 拉原件 + 建任务行）受 ``PARSE_MAX_INFLIGHT_SUBMITS`` 名额约束：满额立刻
   429 + ``Retry-After``，不排队——受理含一次外部下载，排队只会把积压藏进连接池。
"""

import asyncio
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.config.setting import settings
from app.modules.kb.parse_job.pipeline import (
    ParseFileTooLargeError,
    ParseInvalidRequestError,
    fetch_file as _fetch_file,
    validate_file_request as _validate_file_request,
)
from app.modules.kb.parse_job.runner import ParseRequest
from app.modules.kb.parse_job.runner import run_parse_job as _run_parse_job
from app.modules.kb.parse_job.service import KbParseJobService, ParseJobSnapshot
from app.modules.kb.parse_result.preview import refresh_pages

from ...base.errors import (
    DEFAULT_MESSAGES,
    INVALID_REQUEST,
    PARSE_FAILED,
    PAYLOAD_TOO_LARGE,
    RATE_LIMITED,
    ContractApiError,
)
from .schema import (
    ParseJobReceipt,
    ParseJobRequest,
    ParseJobResult,
    ParseJobStatus,
    ParseSuggested,
)

PARSE_JOB_SERVICE = KbParseJobService()

#: 受理名额按事件循环分别缓存：``asyncio.Semaphore`` 一旦排队就绑定当时的循环，模块级单例在
#: 多循环（测试）里会报「bound to a different event loop」；弱键让循环销毁后条目自动消失。
_admission_gates: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _admission_gate() -> asyncio.Semaphore:
    """当前事件循环的受理信号量；并发上限改了就地重建（旧信号量的在途占用不受影响）。"""
    loop = asyncio.get_running_loop()
    limit = max(1, settings.PARSE_MAX_INFLIGHT_SUBMITS)
    cached = _admission_gates.get(loop)
    if cached is None or cached[0] != limit:
        cached = (limit, asyncio.Semaphore(limit))
        _admission_gates[loop] = cached
    return cached[1]


@asynccontextmanager
async def admission_slot() -> AsyncIterator[None]:
    """占用一个受理名额；名额已满立刻 429，不排队。"""
    gate = _admission_gate()
    if gate.locked():
        raise ContractApiError(
            RATE_LIMITED,
            "解析受理已达并发上限（大文件解析期间可能持续 429），请稍后使用原请求重试。",
        )
    await gate.acquire()
    try:
        yield
    finally:
        gate.release()


def _map_parse_error(exc: ParseInvalidRequestError | ParseFileTooLargeError) -> ContractApiError:
    """领域异常 → 契约码：超限 413、其余请求问题 400；领域层不感知 HTTP。"""
    if isinstance(exc, ParseFileTooLargeError):
        return ContractApiError(PAYLOAD_TOO_LARGE, str(exc))
    return ContractApiError(INVALID_REQUEST, str(exc))


def validate_file_request(payload: ParseJobRequest) -> None:
    """类型白名单与声明大小的前置校验（拉取前失败，不产生任务行）。"""
    try:
        _validate_file_request(payload.file_name, payload.file_size)
    except (ParseInvalidRequestError, ParseFileTooLargeError) as exc:
        raise _map_parse_error(exc) from exc


async def fetch_file(url: str) -> bytes:
    """同步拉取 ``file_url`` 并在超限时立刻中断：容量与可读性都必须在 202 之前判掉。"""
    try:
        return await _fetch_file(url)
    except (ParseInvalidRequestError, ParseFileTooLargeError) as exc:
        raise _map_parse_error(exc) from exc


async def create_parse_job_record(payload: ParseJobRequest) -> tuple[ParseJobSnapshot, bool]:
    """把请求快照转成任务行（``#01`` 202 前必须已提交）。"""
    return await PARSE_JOB_SERVICE.create_job(
        job_id=payload.job_id,
        resource_type=payload.resource_type,
        file_meta=_file_meta(payload),
    )


def _file_meta(payload: ParseJobRequest) -> dict[str, Any]:
    """落库的请求快照：``#02`` 不展示它，只用于排障与重放时还原入参。"""
    return {
        "file_name": payload.file_name,
        "file_url": payload.file_url,
        "doc_id": payload.doc_id,
        "version_id": payload.version_id,
        "tenant_id": payload.tenant_id,
        "file_id": payload.file_id,
        "file_size": payload.file_size,
        "metadata": payload.metadata,
        "options": payload.options.model_dump(),
        "prompt_text": payload.prompt_text,
        "model_key": payload.model_key,
    }


async def accept_parse_job(payload: ParseJobRequest) -> tuple[ParseJobSnapshot, bool, bytes]:
    """`#01` 受理：在名额内完成前置校验、同步拉取与任务行提交。

    名额满时立刻 429 而不是排队：受理段包含一次外部下载，排队会把积压藏进连接池，
    调用方等不到可重试的信号。响应后置的解析任务不计入名额——它由后台线程池限流。

    Args:
        payload: 已通过 Pydantic 校验的 `#01` 请求体。

    Returns:
        tuple[ParseJobSnapshot, bool, bytes]: 任务快照、是否新建任务行（幂等回放为 False）、
        202 之前同步拉下来的原件字节。
    """
    async with admission_slot():
        validate_file_request(payload)
        content = await fetch_file(payload.file_url)
        snapshot, created = await create_parse_job_record(payload)
    return snapshot, created, content


async def run_parse_job(payload: ParseJobRequest, content: bytes) -> None:
    """响应后置任务：把契约请求投影成一次执行，并补上「任务失败」的契约词汇。

    失败码与兜底话术落库后由 ``#02`` 原样回传，属于契约侧的词汇，所以由本层注入。

    Args:
        payload: ``#01`` 的请求体（已通过字段校验）。
        content: 202 之前同步拉下来的原件字节。
    """
    await _run_parse_job(
        ParseRequest(
            job_id=payload.job_id,
            file_name=payload.file_name,
            data=content,
            chunk_enabled=payload.options.chunk,
            resource_type=payload.resource_type,
            prompt_text=payload.prompt_text,
            model_key=payload.model_key,
            metadata=payload.metadata,
            language=payload.options.language,
            failure_code=PARSE_FAILED,
            failure_message=DEFAULT_MESSAGES[PARSE_FAILED],
        )
    )


async def get_parse_job_snapshot(job_id: str) -> ParseJobSnapshot | None:
    """``#02`` 读取任务快照（成功态带产物）。"""
    return await PARSE_JOB_SERVICE.get_snapshot(job_id)


def accepted_response(payload: ParseJobRequest, snapshot: ParseJobSnapshot) -> ParseJobReceipt:
    """`#01` 202 受理回执：只回任务 ID 与当前状态，不提前透露结果。

    Args:
        payload: 已通过校验的请求体，`job_id` 取自这里（与入库的任务行一致）。
        snapshot: 受理后读回的任务快照，`status` 取它而不是请求。
    """
    return ParseJobReceipt(job_id=payload.job_id, status=snapshot.status, message="任务已受理，请查询结果。")


def status_response(snapshot: ParseJobSnapshot) -> ParseJobStatus:
    """`#02` 响应投影：成功带 result，失败带 error_code（HTTP 仍为 200）。

    Args:
        snapshot: 任务快照；四态中只有 ``succeeded`` 带产物、``failed`` 带错误码。
    """
    if snapshot.status == "succeeded":
        return ParseJobStatus(
            job_id=snapshot.job_id,
            status=snapshot.status,
            progress=snapshot.progress,
            result=_result_of(snapshot),
        )
    if snapshot.status == "failed":
        return ParseJobStatus(
            job_id=snapshot.job_id,
            status=snapshot.status,
            progress=snapshot.progress,
            error_code=snapshot.error_code or PARSE_FAILED,
            error_message=snapshot.error_message or DEFAULT_MESSAGES[PARSE_FAILED],
        )
    return ParseJobStatus(job_id=snapshot.job_id, status=snapshot.status, progress=snapshot.progress)


def _result_of(snapshot: ParseJobSnapshot) -> ParseJobResult:
    """成功态产物投影。

    页图按当前配置重签 ``image_url``（库里存的那份只作快照）；切片经
    ``ParseResultChunk`` 收窄，后台的 ``edited`` / ``edited_time`` 不外泄。

    Args:
        snapshot: 任务快照；调用方已确认状态为 ``succeeded``。
    """
    return ParseJobResult(
        file_name=str(snapshot.file_meta.get("file_name") or "").strip() or None,
        suggested_doc_type=snapshot.suggested_doc_type or None,
        suggested=ParseSuggested.model_validate(snapshot.suggested) if snapshot.suggested else None,
        pages=refresh_pages(snapshot.pages or []),
        chunks=snapshot.chunks or [],
        warnings=snapshot.warnings or [],
    )
