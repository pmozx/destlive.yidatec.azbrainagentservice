"""文档解析能力：容量校验、拉取原件、解析、切片 / FAQ 提取、页图、建议元数据。

本模块只回答「一份文档怎么变成正文、切片、页图、建议」，不回答「一次任务按什么顺序跑、
每步落什么台账、重跑从哪一步接」——那是 :mod:`app.modules.kb.parse_job.runner` 的事。
两侧共享的只有这里的公开函数：``runner`` 一律通过模块属性取用，因为测试会替换
``pipeline.parse_and_chunk``。

为什么这些能力在领域层而不是契约接入层：

- 它不产出任何契约字段，只产出**落库的产物**（``parse_result`` 的 chunks / pages / suggested）；
- 只要接入层再长一个出口（管理端补解析、批处理重跑），流程必须与 #01 完全一致，
  否则「同一个文件经不同入口解析出不同切片」；
- 类型白名单、容量上限、地址不可读都是业务判定，不是 HTTP 语义。

错误码映射与请求/响应投影留在接入层：领域只抛 :class:`ParseInvalidRequestError`
（请求不合法）与 :class:`ParseFileTooLargeError`（容量超限），不感知 HTTP 状态码。
失败码与兜底话术由调用方传入——它们要落库并由 ``#02`` 原样回传，属于调用方的词汇
（见 :class:`app.modules.kb.parse_job.runner.ParseRequest`）。

关键口径：
1. ``file_url`` 必须在校验期**同步拉完**再返回 202：超限要能回 413、类型不支持和地址
   不可读要能回 400，把文件留到后台任务再拉，调用方只会看到一个永远 queued 的任务；
2. 解析失败属于**任务结果**：``#02`` 仍返回 HTTP 200 + 失败码，不能把异常抛给 #01 的
   调用方（那时 202 早已返回）；
3. 文档与 FAQ 共用结果结构：文档走「解析 → 分片」，FAQ 用 ``prompt_text`` 调模型提取
   「问题标题 + 答案正文」；建议元数据与告警都只做非致命降级，不影响任务成功；
4. 解析/分片复用 ``app.core.rag``（解析 → 分片 → 向量化唯一实现），不在本层另写解析器。
"""

import asyncio
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fastapi import status
from langchain_core.messages import HumanMessage, SystemMessage

from app.config.setting import settings
from app.core.agents import PURPOSE_PARSE_FAQ, load_profile
from app.core.clients import get_llm_client
from app.core.clients.download import DOWNLOAD_TIMEOUT_SECONDS, DownloadError, download_bytes
from app.core.clients.llm import empty_answer, model_failure
from app.core.document import DocumentPreprocessor
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.messages import content_text
from app.core.rag import TextChunk, supported_suffixes
from app.core.rag import parse_and_chunk  # noqa: F401  runner 与测试经本模块属性取用，测试会替换它
from app.core.rag.page_render import render_pdf_pages
from app.utils.page_locator import PageLocator

from ..parse_result.preview import upload_pages
from .service import KbParseJobService
from .step import KbParseStepService

PARSE_JOB_SERVICE = KbParseJobService()
STEP_SERVICE = KbParseStepService()

# 预处理器的信号量是进程级共享的，因此整条流水线复用同一个实例即可（无状态）
PREPROCESSOR = DocumentPreprocessor()

# FAQ 提取的质量与格式约束（prompt_text 由 GSI 提供，这里补「输出形状 + 条目自足」的硬约束）。
# 两类噪声必须堵住：问题脱离原文就看不懂（「它有哪些特点？」）、答案是半句话（「该研究旨在」），
# 这类条目入库后即使被检索命中，也回答不了用户。
_FAQ_FORMAT_INSTRUCTION = """请从给定文档中提取常见问题（FAQ）。只依据原文作答，不得编造原文没有的事实。
输出必须是严格的 JSON 数组，每项形如 {"question": "问题标题", "answer": "答案正文"}；不要输出 JSON 以外的任何解释文字。
每条必须同时满足以下要求，不满足就整条不输出，不要交半成品：
1. question 是完整、脱离原文也能看懂的独立问句：主语或对象要写具体（文档标题、系统名、研究方法、数据集等），
   不得用「该研究」「本文」「上述」「它」这类没有指代的说法，也不要输出「目的是什么？」这种缺少主语的泛问；
2. answer 必须是完整的句子，能独立回答 question：不得停在「旨在」「来自」「包括」「如下」「以及」这类话没说完的地方，
   不得用省略号截断，不得只写「同上」「参见上文」；
3. answer 要给出具体的结论、名称、数值或步骤，不能只是把问题换个说法复述一遍；
4. 原文本身断句不完整或缺关键信息时，跳过该条，不要猜测，也不要用自己的解释去补全。"""

# 答案残缺的外观特征：话没说完就收尾（悬空短语 + 可选标点），或被省略号截断。
# 提示词已要求模型不许这样输出，这里兜住模型不听话的情况：宁可少一条，也不入库半句话。
_INCOMPLETE_ANSWER_TAIL = re.compile(
    r"(?:旨在|来自|包括|包含|如下|以及|用于|其中|例如)[、，,：:；;（(【\[「“]*$|(?:…+|\.{3,})$"
)

# 模型调用键：GSI 当前默认传 default，映射到用途槽位（槽位为空再回落 LLM_MODEL）
_DEFAULT_MODEL_KEY = "default"

_JSON_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


class ParseInvalidRequestError(Exception):
    """请求不合法：类型不在白名单、文件地址不可读、内容为空或缺 ``prompt_text``。"""


class ParseFileTooLargeError(Exception):
    """文件超过大小上限：既不截断也不降级解析（截断后的产物会被当成完整内容写库）。"""


def max_file_bytes() -> int:
    """当前生效的单文件上限：取配置 ``PARSE_MAX_FILE_BYTES``（默认 10MB），运行时读取。"""
    return settings.PARSE_MAX_FILE_BYTES


def validate_file_request(file_name: str, file_size: int | None) -> None:
    """类型白名单与声明大小的前置校验（拉取前失败，不产生任务行）。"""
    suffix = Path(file_name).suffix.lower()
    if suffix not in supported_suffixes():
        raise ParseInvalidRequestError(
            f"暂不支持解析 {suffix or '无后缀'} 文件；已接入：{'/'.join(supported_suffixes())}。"
        )
    limit = max_file_bytes()
    if file_size is not None and file_size > limit:
        raise ParseFileTooLargeError(f"文件超过 {limit // (1024 * 1024)}MB 上限。")


async def fetch_file(url: str, *, max_bytes: int | None = None) -> bytes:
    """流式拉取 ``file_url`` 并在超限时立刻中断（下载实现与单例在 ``core.clients.download``）。"""
    limit = max_bytes if max_bytes is not None else max_file_bytes()
    try:
        return await download_bytes(url, max_bytes=limit, timeout=DOWNLOAD_TIMEOUT_SECONDS)
    except DownloadError as exc:
        if exc.too_large:
            raise ParseFileTooLargeError(str(exc)) from exc
        raise ParseInvalidRequestError(str(exc)) from exc


def build_result_chunks(
    pieces: Sequence[TextChunk],
    page_map: Sequence[tuple[str, int]],
    *,
    enabled: bool,
) -> list[dict[str, Any]]:
    """把分片投影成产物结构：``seq`` 从 1 起，页码/小标题有信息才回填（无则省略）。

    ``pieces`` 由调用方给，本函数只做投影、不承担切片策略：首次解析直接用 extract
    步切好的分片（保住原有顺序），换切块口径重跑 chunk 步时用 ``split_text`` 现切。
    """
    if not enabled:
        return []
    locator = PageLocator(list(page_map))
    rows: list[dict[str, Any]] = []
    for chunk in pieces:
        item: dict[str, Any] = {
            "seq": chunk.index + 1,
            "content": chunk.content,
            "source_type": "text",
        }
        page_no = locator.locate(chunk.content)
        if page_no is not None:
            item["page_from"] = page_no
            item["page_to"] = page_no
        heading = str(chunk.meta.get("section_title") or "").strip()
        if heading:
            item["heading"] = heading
        rows.append(item)
    return rows


def _json_array(raw: str) -> list[Any]:
    """从模型输出中取出 JSON 数组：兼容 ```json 围栏与前后解释文字。"""
    text = _JSON_FENCE.sub("", raw.strip()).strip()
    candidates = [text]
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(payload, dict):
            payload = payload.get("faqs") or payload.get("items") or payload.get("data")
        if isinstance(payload, list):
            return payload
    raise CustomException(msg="FAQ 提取结果不是合法的 JSON 数组。", status_code=status.HTTP_502_BAD_GATEWAY)


def _faq_chunks(items: list[Any], *, page_map: list[tuple[str, int]]) -> tuple[list[dict[str, Any]], int]:
    """把模型返回的问答对投影成产物切片，返回 ``(chunks, 跳过条数)``。

    跳过三类条目：非对象、缺问题或答案、答案是半句话（见 :data:`_INCOMPLETE_ANSWER_TAIL`）。
    """
    locator = PageLocator(page_map)
    chunks: list[dict[str, Any]] = []
    skipped = 0
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        question = str(item.get("question") or item.get("title") or item.get("q") or "").strip()
        answer = str(item.get("answer") or item.get("content") or item.get("a") or "").strip()
        if not question or not answer or _INCOMPLETE_ANSWER_TAIL.search(answer):
            skipped += 1
            continue
        row: dict[str, Any] = {
            "seq": len(chunks) + 1,
            "heading": question,
            "content": answer,
            "source_type": "text",
        }
        page_no = locator.locate(answer)
        if page_no is not None:
            row["page_from"] = page_no
            row["page_to"] = page_no
        chunks.append(row)
    return chunks, skipped


async def build_faq_chunks(
    document_text: str,
    *,
    prompt_text: str,
    model_key: str | None,
    language: str,
    page_map: list[tuple[str, int]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """按 GSI 提示词调模型提取 FAQ；返回 ``(chunks, warnings)``。

    模型未配置、调用失败或超过 ``PARSE_FAQ_TIMEOUT`` 都会抛出可读异常，由任务统一落成
    ``failed``（这是 FAQ 的硬依赖，不做「悄悄退化成普通文档切片」的降级，
    否则调用方会拿到与提示词无关的结果）。

    Args:
        document_text: 已归一化的文档正文，超长时按 ``PARSE_FAQ_MAX_CHARS`` 截断。
        prompt_text: GSI 下发的 FAQ 提取提示词原文。
        model_key: 指定的模型标识；``default`` 或空串走用途槽位。
        language: 文档语言，随正文一起交给模型。
        page_map: ``(片段原文, 页码)`` 列表，用于回填 FAQ 切片的页码。

    Returns:
        ``(chunks, warnings)``：切好的 FAQ 切片与被截断等提示语。
    """
    text = document_text.strip()
    warnings: list[str] = []
    if len(text) > settings.PARSE_FAQ_MAX_CHARS:
        text = text[: settings.PARSE_FAQ_MAX_CHARS]
        warnings.append(
            f"文档正文超过 {settings.PARSE_FAQ_MAX_CHARS} 字符，FAQ 提取仅使用前 {settings.PARSE_FAQ_MAX_CHARS} 字符。"
        )

    client = get_llm_client()
    messages = [
        SystemMessage(content=f"{prompt_text.strip()}\n\n{_FAQ_FORMAT_INSTRUCTION}"),
        HumanMessage(content=f"文档语言：{language}\n\n文档正文：\n{text}"),
    ]
    # GSI 可指定模型标识；传 default（或空串）时走用途槽位，槽位再回落配置表默认行/env
    override = model_key.strip() if model_key else ""
    profile = await load_profile(
        PURPOSE_PARSE_FAQ,
        key=override if override and override != _DEFAULT_MODEL_KEY else None,
    )
    try:
        # 必须有整体预算：模型走流式，httpx 的读超时会被每片数据重置，
        # 半开连接或服务端极慢输出下可以无限期不返回（任务永远停在 35%）。
        message = await asyncio.wait_for(
            client.chat_model(profile).ainvoke(messages),
            timeout=profile.timeout,
        )
    except TimeoutError as exc:
        raise CustomException(
            msg=f"FAQ 提取超时（超过 {settings.PARSE_FAQ_TIMEOUT:.0f} 秒未返回），请缩小文档或分段后重新提交。",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        ) from exc
    except CustomException:
        raise
    except Exception as exc:  # noqa: BLE001 上游异常统一成可读的 502
        raise model_failure(exc) from exc
    answer = content_text(message.content)
    if not answer:
        raise empty_answer()
    chunks, skipped = _faq_chunks(_json_array(answer), page_map=page_map)
    if skipped:
        warnings.append(f"FAQ 提取结果中有 {skipped} 条缺少问题或答案、或答案未写完，已跳过。")
    if not chunks:
        raise CustomException(msg="FAQ 提取结果为空：未找到有效的问题与答案。", status_code=status.HTTP_502_BAD_GATEWAY)
    return chunks, warnings


def _text_value(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def build_suggested(
    metadata: dict[str, Any] | None,
    text: str,
    file_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """生成建议元数据：优先复用页面已填值，缺失时从正文推导（不额外调用模型）。

    GSI 已经传入 title/summary/tags/doc_type，这些本身就是页面侧的建议口径；
    文档没有填写时，用首个标题行与正文首段兜底，保证 ``suggested`` 不是空壳。
    """
    meta = metadata or {}
    title = _text_value(meta.get("title"))
    if not title:
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        title = re.sub(r"^#{1,6}\s*", "", first_line).strip()
    if not title:
        title = Path(file_name).stem

    summary = _text_value(meta.get("summary"))
    if not summary:
        body = " ".join(
            line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
        )
        summary = body[:200]

    raw_tags = meta.get("tags")
    tags = [str(item).strip() for item in raw_tags if str(item).strip()] if isinstance(raw_tags, list) else []

    suggested: dict[str, Any] = {}
    if title:
        suggested["title"] = title
    if summary:
        suggested["summary"] = summary
    if tags:
        suggested["tags"] = tags
    doc_type = _text_value(meta.get("doc_type")) or None
    return (suggested or None), doc_type


async def build_pages(
    job_id: str,
    data: bytes,
) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """PDF 页图渲染 → 上传对象存储；返回 ``(pages, warnings, 失败原因)``。

    失败原因非空表示没拿到页图（渲染或上传失败），调用方记为「非致命失败」：
    页图只是辅助预览，不该让整份文档解析失败。

    Args:
        job_id: 任务标识，用作对象键前缀。
        data: 归一化之后的 PDF 字节。

    Returns:
        tuple[list[dict[str, Any]], list[str], str | None]: 页图元数据、告警与失败原因。
    """
    warnings: list[str] = []
    try:
        rendered = await asyncio.to_thread(
            render_pdf_pages,
            data,
            max_pages=settings.PARSE_PREVIEW_MAX_PAGES,
            scale=settings.PARSE_PREVIEW_SCALE,
        )
    except Exception as exc:  # noqa: BLE001 渲染失败不影响解析结果
        logger.warning("PDF 页图渲染失败（job_id={}）：{}", job_id, exc)
        return [], ["PDF 页图渲染失败，未返回预览图。"], f"PDF 页图渲染失败：{exc}"
    if rendered.pages and rendered.total_pages > len(rendered.pages):
        warnings.append(f"文档共 {rendered.total_pages} 页，仅返回前 {len(rendered.pages)} 页预览图。")
    try:
        # boto3 上传是同步阻塞调用，放线程里跑，避免拖住事件循环
        pages = await asyncio.to_thread(upload_pages, job_id, rendered.pages)
    except Exception as exc:  # noqa: BLE001 上传失败不影响解析结果
        logger.warning("页图预览保存失败（job_id={}）：{}", job_id, exc)
        warnings.append("页图预览保存失败，未返回预览图。")
        return [], warnings, f"页图上传对象存储失败：{exc}"
    return pages, warnings, None
