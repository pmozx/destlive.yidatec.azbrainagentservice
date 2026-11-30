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
3. 文档与 FAQ 共用结果结构：文档走「解析 → 分片」，FAQ 用「业务约束 + 骨架」调模型提取
   「问题标题 + 答案正文」；建议元数据先让模型给候选、失败回落规则。后两步都只做非致命降级，
   不影响任务成功；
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
from app.core.agents import ModelProfile
from app.core.agents.assembly import compose_system_prompt
from app.core.clients import get_llm_client
from app.core.clients.download import DownloadError, download_bytes
from app.core.clients.llm import empty_answer, model_failure
from app.core.document import DocumentPreprocessor
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.messages import content_text
from app.core.rag import TextChunk, supported_suffixes
from app.core.rag import parse_and_chunk  # noqa: F401  runner 与测试经本模块属性取用，测试会替换它
from app.core.rag.page_render import render_pdf_pages

from ..parse_result.preview import upload_pages
from .page_marks import leading_page, strip_markers
from .service import KbParseJobService
from .step import KbParseStepService

PARSE_JOB_SERVICE = KbParseJobService()
STEP_SERVICE = KbParseStepService()

# 预处理器的信号量是进程级共享的，因此整条流水线复用同一个实例即可（无状态）
PREPROCESSOR = DocumentPreprocessor()

# 答案残缺的外观特征：话没说完就收尾（悬空短语 + 可选标点），或被省略号截断。
# 提示词已要求模型不许这样输出，这里兜住模型不听话的情况：宁可少一条，也不入库半句话。
_INCOMPLETE_ANSWER_TAIL = re.compile(
    r"(?:旨在|来自|包括|包含|如下|以及|用于|其中|例如)[、，,：:；;（(【\[「“]*$|(?:…+|\.{3,})$"
)

#: 建议元数据的 ``doc_type`` 取值（契约 §六.01 的七值枚举）：模型给的值不在这里就丢弃，
#: 页面自己传的值不做过滤（那是调用方的既有口径）
DOC_TYPE_OPTIONS = ("Document", "FAQ", "Code", "API", "Test", "Runbook", "Handover")

# 建议元数据的字段上限（契约 #02 的取值口径）：超长截断，空值丢弃
_SUGGESTED_TITLE_CHARS = 100
_SUGGESTED_SUMMARY_CHARS = 200
_SUGGESTED_TAG_LIMIT = 5

_JSON_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


class ParseInvalidRequestError(Exception):
    """请求不合法：类型不在白名单、文件地址不可读、内容为空或缺 ``prompt_text``。"""


class ParseFileTooLargeError(Exception):
    """文件超过大小上限：既不截断也不降级解析（截断后的产物会被当成完整内容写库）。"""


def max_file_bytes() -> int:
    """当前生效的单文件上限：取配置 ``PARSE_MAX_FILE_BYTES``（默认 200MB），运行时读取。"""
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


def document_limit_error(*, pages: int, chars: int) -> str | None:
    """单任务规模判定：返回给调用方看的拒绝话术，未超限返回 ``None``。

    页数与正文长度只有解析完才知道，所以这是**事后**判定：任务直接 failed 并写清
    原因，不静默截断——截断后的产物会被当成完整内容写库，那比拒绝更难发现。

    Args:
        pages: 解析出的实际页数；0 表示该文档没有分页信息（txt/md/csv），不计页数。
        chars: 解析出的正文字符数。

    Returns:
        str | None: 超限提示（含拆分建议），未超限为 ``None``。
    """
    if pages > settings.PARSE_MAX_DOC_PAGES:
        return (
            f"文档共 {pages} 页，超过单任务上限 {settings.PARSE_MAX_DOC_PAGES} 页；"
            "请按章节拆分为多个解析任务后分别提交。"
        )
    if chars > settings.PARSE_MAX_DOC_CHARS:
        return (
            f"文档正文 {chars} 字符，超过单任务上限 {settings.PARSE_MAX_DOC_CHARS} 字符；"
            "请按章节拆分为多个解析任务后分别提交。"
        )
    return None


async def fetch_file(url: str, *, max_bytes: int | None = None) -> bytes:
    """流式拉取 ``file_url`` 并在超限时立刻中断（下载实现与单例在 ``core.clients.download``）。

    Args:
        url: 待拉取的 http/https 地址。
        max_bytes: 本次调用的字节上限；省略时取当前配置的单文件上限。
    """
    limit = max_bytes if max_bytes is not None else max_file_bytes()
    try:
        return await download_bytes(url, max_bytes=limit)
    except DownloadError as exc:
        if exc.too_large:
            raise ParseFileTooLargeError(str(exc)) from exc
        raise ParseInvalidRequestError(str(exc)) from exc


def build_result_chunks(
    pieces: Sequence[TextChunk],
    *,
    enabled: bool,
) -> list[dict[str, Any]]:
    """把分片投影成产物结构：``seq`` 从 1 起，页码由片首页标记读出。

    页码口径（见 :mod:`app.modules.kb.parse_job.page_marks`）：

    - **片首即标记**：本片从该页起头，取它，``page_to`` 恒等于它；
    - 片内后段才出现标记（跨页分片）：记**起始页**，即沿用前一片的页号——片内那个
      标记属于下一页，拿它当本片页码会整体往后推一页；
    - 片内无标记：同样沿用前一片（标记只标页首，正文延续不会重复标）；
    - 全文无标记（txt/md/csv 等无分页文档）：恒为第 1 页。

    标记是定位用的脚手架：投影前必须剥离，``content`` 与向量都不能带它。

    Args:
        pieces: 有序分片（切块策略在 ``core.rag``，本函数只做投影）。
        enabled: 调用方是否要切片；关掉时返回空列表。

    Returns:
        list[dict[str, Any]]: 产物切片，``seq`` 连续、页码为 1 起整数。
    """
    if not enabled:
        return []
    rows: list[dict[str, Any]] = []
    current_page = 1
    for chunk in pieces:
        start_page = leading_page(chunk.content)
        if start_page is not None:
            current_page = start_page
        content, _ = strip_markers(chunk.content)
        item: dict[str, Any] = {
            "seq": chunk.index + 1,
            "content": content,
            "source_type": "text",
            "page_from": current_page,
            "page_to": current_page,
        }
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


def _page_int(value: Any) -> int | None:
    """把模型给的页码归一成整数：布尔、小数与非数字文本都不算页码。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    return int(text) if re.fullmatch(r"[+-]?\d+", text) else None


def _faq_page(item: dict[str, Any], page_count: int) -> tuple[int, int] | None:
    """从 ``pages`` 取最小页，返回 ``(页号, 越界元素数)``；有分页但没可用页码返回 ``None``。

    GSI 口径：跨页取最小页、不接受区间。``page_count`` 为 0 表示该文档没有分页信息：
    正文里没有标记可供模型指认，所以**不要求**它回报页码——给了也只按第 1 页记，
    没给同样记第 1 页（否则无分页文档的 FAQ 会因缺页码整份被跳过、最终 502）。
    有分页时越界元素夹取到 1..N 并计数（每个元素一次），由调用方汇总进告警。
    """
    raw = item.get("pages")
    values = raw if isinstance(raw, list) else [raw]
    pages: list[int] = []
    out_of_range = 0
    for value in values:
        page = _page_int(value)
        if page is None:
            continue
        if page_count >= 1 and not 1 <= page <= page_count:
            out_of_range += 1
            page = min(max(page, 1), page_count)
        pages.append(page)
    if page_count < 1:
        return 1, 0
    if not pages:
        return None
    return min(pages), out_of_range


def _faq_chunks(items: list[Any], *, page_count: int) -> tuple[list[dict[str, Any]], int, int]:
    """把模型返回的问答对投影成产物切片，返回 ``(chunks, 跳过条数, 越界页数)``。

    跳过四类条目：非对象、缺问题或答案、答案是半句话（见 :data:`_INCOMPLETE_ANSWER_TAIL`）、
    以及没有可用 ``pages`` 的条目。页码不再反查正文：模型按模板回报答案依据所在的页，
    服务端取最小值写入 ``page_from``，``page_to`` 恒等于它。
    """
    chunks: list[dict[str, Any]] = []
    skipped = 0
    out_of_range = 0
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        question = str(item.get("question") or item.get("title") or item.get("q") or "").strip()
        answer = str(item.get("answer") or item.get("content") or item.get("a") or "").strip()
        if not question or not answer or _INCOMPLETE_ANSWER_TAIL.search(answer):
            skipped += 1
            continue
        located = _faq_page(item, page_count)
        if located is None:
            skipped += 1
            continue
        page_no, clamped = located
        out_of_range += clamped
        row: dict[str, Any] = {
            "seq": len(chunks) + 1,
            "heading": question,
            "content": answer,
            "source_type": "text",
            "page_from": page_no,
            "page_to": page_no,
        }
        chunks.append(row)
    return chunks, skipped, out_of_range


async def build_faq_chunks(
    document_text: str,
    *,
    prompt_text: str,
    bone: str,
    profile: ModelProfile,
    language: str,
    page_count: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """把「业务约束 + 骨架」发给模型提取 FAQ；返回 ``(chunks, warnings)``。

    模型未配置、调用失败或超过档案预算都会抛出可读异常，由任务统一落成 ``failed``
    （这是 FAQ 的硬依赖，不做「悄悄退化成普通文档切片」的降级，否则调用方会拿到与
    提示词无关的结果）。

    骨架与档案都由调用方从场景取（``AgentRuntime.scene(SCENE_PARSE_FAQ)``）：本函数不读
    配置表，只负责合成与一次调用——这样「改模板就改行为」对 FAQ 与问答是同一份保证。

    Args:
        document_text: 一段待抽取的正文；分段由调用方负责，本函数只在超出
            ``PARSE_FAQ_MAX_CHARS`` 时做兜底截断（重叠与标记开销可能让某段略超预算）。
        prompt_text: 契约下发的业务约束原文。
        bone: 骨架正文（模板发布版，调用方已按本轮语言渲染）。
        profile: 本场景的模型档案（模型键、采样参数、预算）。
        language: 文档语言，随正文一起交给模型。
        page_count: 文档总页数，即模型可回报的页号上界；0 表示该文档没有分页信息，
                    此时 HumanMessage 明说页码一律写 1，``_faq_page`` 也不再校验。

    Returns:
        ``(chunks, warnings)``：切好的 FAQ 切片与被截断、跳条、越界夹取等提示语。
    """
    text = document_text.strip()
    warnings: list[str] = []
    if len(text) > settings.PARSE_FAQ_MAX_CHARS:
        text = text[: settings.PARSE_FAQ_MAX_CHARS]
        warnings.append(
            f"文档正文超过 {settings.PARSE_FAQ_MAX_CHARS} 字符，FAQ 提取仅使用前 {settings.PARSE_FAQ_MAX_CHARS} 字符。"
        )

    client = get_llm_client()
    # 无分页文档（txt/md/csv）正文里没有任何页标记：必须明说「页码写 1」，
    # 否则模板要求 pages 非空、正文又不给标记，模型只能交白卷（整份 0 条 → 502）
    if page_count:
        page_hint = f"文档共 {page_count} 页，页码取值 1..{page_count}。"
    else:
        page_hint = "文档没有分页信息，pages 一律写 [1]。"
    messages = [
        SystemMessage(content=compose_system_prompt(bone, prompt_text)),
        HumanMessage(content=f"文档语言：{language}\n{page_hint}\n\n文档正文：\n{text}"),
    ]
    # 档案的预算由用途决定（PARSE_FAQ_TIMEOUT）；档案没写时按配置兜底，读数口径与旧版一致
    timeout = profile.timeout or settings.PARSE_FAQ_TIMEOUT
    try:
        # 必须有整体预算：模型走流式，httpx 的读超时会被每片数据重置，
        # 半开连接或服务端极慢输出下可以无限期不返回（任务永远停在 35%）。
        message = await asyncio.wait_for(
            client.chat_model(profile).ainvoke(messages),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise CustomException(
            msg=f"FAQ 提取超时（超过 {timeout:.0f} 秒未返回），请缩小文档或分段后重新提交。",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        ) from exc
    except CustomException:
        raise
    except Exception as exc:  # noqa: BLE001 上游异常统一成可读的 502
        raise model_failure(exc) from exc
    answer = content_text(message.content)
    if not answer:
        raise empty_answer()
    chunks, skipped, out_of_range = _faq_chunks(_json_array(answer), page_count=page_count)
    if skipped:
        warnings.append(
            f"FAQ 提取结果中有 {skipped} 条缺少问题或答案、答案未写完或未给出页码，已跳过。"
        )
    if out_of_range:
        warnings.append(
            f"FAQ 提取结果中有 {out_of_range} 个页码超出 1..{page_count}，已夹取到边界。"
        )
    # 空结果不算失败：单段为空是正常的（模型在这段确实没找到问答），
    # 「整份文档一条都没抽到」由分段编排层在合并去重之后统一判定
    return chunks, warnings


def _text_value(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _tag_list(raw: Any) -> list[str]:
    """把 tags 归一成去重去空的短列表：超上限截断，逗号串按分隔符拆开。

    页面传的值与模型给的值都从这里过一遍：契约 #02 的 ``tags`` 是标签列表，
    重复标签或空串会原样进检索侧，等于给同一份文档打两次同样的标签。
    """
    items: list[Any]
    if isinstance(raw, str):
        items = re.split(r"[,，;；\s]+", raw)
    elif isinstance(raw, list):
        items = raw
    else:
        return []
    tags: list[str] = []
    for item in items:
        tag = _text_value(item)
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= _SUGGESTED_TAG_LIMIT:
            break
    return tags


def _json_object(raw: str) -> dict[str, Any]:
    """从模型输出中取出 JSON 对象：兼容 ```json 围栏与前后解释文字。"""
    text = _JSON_FENCE.sub("", raw.strip()).strip()
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(payload, dict):
            return payload
    raise CustomException(msg="建议元数据结果不是合法的 JSON 对象。", status_code=status.HTTP_502_BAD_GATEWAY)


def _validated_meta(payload: dict[str, Any]) -> dict[str, Any]:
    """按契约 #02 的口径裁一遍模型输出：空值丢弃、超长截断、``doc_type`` 枚举外丢弃。"""
    suggested: dict[str, Any] = {}
    title = _text_value(payload.get("title"))[:_SUGGESTED_TITLE_CHARS]
    if title:
        suggested["title"] = title
    summary = _text_value(payload.get("summary"))[:_SUGGESTED_SUMMARY_CHARS]
    if summary:
        suggested["summary"] = summary
    tags = _tag_list(payload.get("tags"))
    if tags:
        suggested["tags"] = tags
    doc_type = _text_value(payload.get("doc_type"))
    if doc_type in DOC_TYPE_OPTIONS:
        suggested["doc_type"] = doc_type
    return suggested


def _page_metadata_complete(metadata: dict[str, Any] | None) -> bool:
    """页面侧四个字段是否都已填：填齐就不必调模型（页面值本来就是最终口径）。"""
    meta = metadata or {}
    return bool(
        _text_value(meta.get("title"))
        and _text_value(meta.get("summary"))
        and _text_value(meta.get("doc_type"))
        and _tag_list(meta.get("tags"))
    )


async def _model_metadata(
    text: str,
    *,
    file_name: str,
    bone: str,
    profile: ModelProfile,
) -> dict[str, Any]:
    """让模型按骨架给一版候选元数据；只做调用与 JSON 解析，校验交给调用方。"""
    client = get_llm_client()
    messages = [
        SystemMessage(content=bone),
        HumanMessage(content=f"文件名：{file_name}\n\n文档正文：\n{text}"),
    ]
    timeout = profile.timeout or settings.PARSE_SUGGEST_TIMEOUT
    try:
        message = await asyncio.wait_for(
            client.chat_model(profile).ainvoke(messages),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise CustomException(
            msg=f"建议元数据生成超时（超过 {timeout:.0f} 秒未返回）。",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        ) from exc
    except CustomException:
        raise
    except Exception as exc:  # noqa: BLE001 上游异常统一成可读的 502
        raise model_failure(exc) from exc
    answer = content_text(message.content)
    if not answer:
        raise empty_answer()
    return _json_object(answer)


async def suggest_metadata(
    metadata: dict[str, Any] | None,
    text: str,
    file_name: str,
    *,
    bone: str,
    profile: ModelProfile,
) -> tuple[dict[str, Any] | None, str | None, list[str]]:
    """生成建议元数据：页面已填值优先 → 模型建议 → 规则兜底。

    这是**非致命**步骤：场景缺失、超时、上游异常、JSON 不合法都只回落规则并写一条
    warning，任务照常成功——建议元数据只是调用方的起草稿，不该让它拖垮整份解析。

    Args:
        metadata: 调用方传入的元数据（页面已填值，可能是空）。
        text: 已归一化的文档正文。
        file_name: 原始文件名，模型与规则共用的兜底标题来源。
        bone: 骨架正文（模板发布版，已按本轮语言渲染）。
        profile: 本场景的模型档案。

    Returns:
        ``(suggested, doc_type, warnings)``：合并后的建议、文档类型与降级提示。
    """
    meta = metadata or {}
    warnings: list[str] = []
    if _page_metadata_complete(meta):
        return build_suggested(meta, text, file_name)[0], _text_value(meta.get("doc_type")) or None, warnings

    model_meta: dict[str, Any] = {}
    body = text.strip()
    if not body:
        warnings.append("文档正文为空，建议元数据按规则推导。")
    else:
        if len(body) > settings.PARSE_SUGGEST_MAX_CHARS:
            body = body[: settings.PARSE_SUGGEST_MAX_CHARS]
            warnings.append(
                f"文档正文超过 {settings.PARSE_SUGGEST_MAX_CHARS} 字符，"
                f"建议元数据仅使用前 {settings.PARSE_SUGGEST_MAX_CHARS} 字符。"
            )
        try:
            model_meta = _validated_meta(await _model_metadata(body, file_name=file_name, bone=bone, profile=profile))
        except Exception as exc:  # noqa: BLE001 建议元数据只降级，从不影响任务成功
            logger.warning("建议元数据生成失败，回落规则推导（file_name={}）：{}", file_name, exc)
            warnings.append("AI 建议元数据生成失败，已按规则推导。")

    rule_suggested, rule_doc_type = build_suggested(meta, text, file_name)
    # 三个来源按优先级逐字段取：页面已填值 → 模型候选 → 规则推导（规则版永远有值，
    # 所以必须先显式取页面值与模型值，不能直接拿规则结果打底）
    page_values: dict[str, Any] = {
        "title": _text_value(meta.get("title"))[:_SUGGESTED_TITLE_CHARS],
        "summary": _text_value(meta.get("summary"))[:_SUGGESTED_SUMMARY_CHARS],
        "tags": _tag_list(meta.get("tags")),
    }
    suggested: dict[str, Any] = {}
    for key in ("title", "summary", "tags"):
        value = page_values[key] or model_meta.get(key) or (rule_suggested or {}).get(key)
        if value:
            suggested[key] = value
    doc_type = _text_value(meta.get("doc_type")) or model_meta.get("doc_type") or rule_doc_type
    return (suggested or None), doc_type, warnings


def build_suggested(
    metadata: dict[str, Any] | None,
    text: str,
    file_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """规则兜底的建议元数据：优先复用页面已填值，缺失时从正文推导（不调用模型）。

    GSI 已经传入 title/summary/tags/doc_type，这些本身就是页面侧的建议口径；
    文档没有填写时，用首个标题行与正文首段兜底，保证 ``suggested`` 不是空壳。
    模型侧的建议（见 :func:`suggest_metadata`）只是候选，这里始终是不会失败的那一版。

    Args:
        metadata: 调用方传入的元数据（页面已填值，可能是空）。
        text: 已归一化的文档正文。
        file_name: 原始文件名，标题的最后一级兜底。

    Returns:
        ``(suggested, doc_type)``：按契约字段收口后的建议与文档类型（未填为空）。
    """
    meta = metadata or {}
    title = _text_value(meta.get("title"))[:_SUGGESTED_TITLE_CHARS]
    if not title:
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        title = re.sub(r"^#{1,6}\s*", "", first_line).strip()[:_SUGGESTED_TITLE_CHARS]
    if not title:
        title = Path(file_name).stem[:_SUGGESTED_TITLE_CHARS]

    summary = _text_value(meta.get("summary"))[:_SUGGESTED_SUMMARY_CHARS]
    if not summary:
        body = " ".join(
            line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
        )
        summary = body[:_SUGGESTED_SUMMARY_CHARS]

    tags = _tag_list(meta.get("tags"))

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
