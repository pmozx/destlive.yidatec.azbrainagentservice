"""FAQ 单段抽取：一段正文怎么变成「问题 + 答案」切片。

与上层分工：:mod:`app.modules.kb.parse_job.faq_segments` 回答「一份长文档切几段」，
:mod:`app.modules.kb.parse_job.faq_extract` 回答「哪段做完了、失败了从哪段继续」，
本模块只回答「给定一段正文，调一次模型并把它的话投影成产物」。

骨架与档案都由调用方从场景取（``AgentRuntime.scene(SCENE_PARSE_FAQ)``）：本模块不读
配置表，只负责合成与一次调用——这样「改模板就改行为」对 FAQ 与问答是同一份保证。

模型撞上输出上限时抛 :class:`FaqOutputTruncated`：那是配置问题（模型行的
``max_tokens`` 或段字符预算太小），调用方**不应重试**同一段。
"""

import asyncio
import re
from typing import Any

from fastapi import status
from langchain_core.messages import HumanMessage, SystemMessage

from app.config.setting import settings
from app.core.agents import ModelProfile
from app.core.agents.assembly import compose_system_prompt
from app.core.agents.profiles import purpose_timeout
from app.core.clients import get_llm_client
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.messages import content_text

from .json_output import json_array

#: 答案残缺的外观特征：话没说完就收尾（悬空短语 + 可选标点），或被省略号截断。
#: 提示词已要求模型不许这样输出，这里兜住模型不听话的情况：宁可少一条，也不入库半句话。
_INCOMPLETE_ANSWER_TAIL = re.compile(
    r"(?:旨在|来自|包括|包含|如下|以及|用于|其中|例如)[、，,：:；;（(【\[「“]*$|(?:…+|\.{3,})$"
)

#: 模型因输出上限停下的结束原因：OpenAI 兼容口径是 ``length``，Anthropic 口径是 ``max_tokens``
_TRUNCATED_FINISH = frozenset({"length", "max_tokens"})


class FaqOutputTruncated(CustomException):
    """FAQ 抽取的输出被模型上限截断：**重试同样的预算没有意义**，调用方不该再试。

    截断是配置问题（模型行的 ``max_tokens`` 太小），不是上游抖动：同一段同一预算重发，
    只会再买一次半截 JSON 或空正文。原先它被冒充成「不是合法的 JSON 数组」或「返回空
    内容」，且要在同一段上白烧三轮重试，排障时容易被误读成提示词/模型问题。
    """


def _finish_reason(message: Any) -> str:
    """模型消息的结束原因（小写）；没有元数据时返回空串。"""
    meta = getattr(message, "response_metadata", None) or {}
    return str(meta.get("finish_reason") or "").strip().lower()


def _truncated_error(profile: ModelProfile, answer: str) -> FaqOutputTruncated:
    """记录截断的排障细节；对外只返回不暴露模型与配置的话术。"""
    limit = profile.params.get("max_tokens")
    cap = str(int(limit)) if isinstance(limit, int) else "未配置（厂商默认）"
    logger.warning(
        "FAQ 提取输出被截断：parse-faq 引用的模型行 {} 的 max_tokens={}，已收到 {} 字；"
        "请调大该行的 max_tokens，或调小段预算 PARSE_FAQ_MAX_CHARS（当前 {} 字符）",
        profile.label,
        cap,
        len(answer),
        settings.PARSE_FAQ_MAX_CHARS,
    )
    return FaqOutputTruncated(
        msg="FAQ 提取输出不完整。",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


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
    提示词无关的结果）。模型撞上输出上限时抛 :class:`FaqOutputTruncated`：那是配置
    问题，调用方**不应重试**同一段。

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
    # 整体预算来自用途口径（PARSE_FAQ_TIMEOUT），与模型行上的 timeout（客户端读超时）无关：
    # 行值会把 300 秒压到 60 秒，那正是这条链路曾长期被截断/超时掩盖的成因之一
    timeout = purpose_timeout(profile.purpose) or settings.PARSE_FAQ_TIMEOUT
    try:
        # 必须有整体预算：模型走流式，httpx 的读超时会被每片数据重置，
        # 半开连接或服务端极慢输出下可以无限期不返回（任务永远停在 35%）。
        message = await asyncio.wait_for(
            client.chat_model(profile).ainvoke(messages),
            timeout=timeout,
        )
    except TimeoutError as exc:
        logger.warning("FAQ 提取超时（超过 {:.0f} 秒未返回）", timeout)
        raise CustomException(
            msg="FAQ 提取超时，请稍后重试。",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        ) from exc
    except CustomException:
        raise
    except Exception as exc:  # noqa: BLE001 上游异常统一成对外简明话术，细节留在异常链与日志
        logger.warning("FAQ 提取模型调用失败：{}", exc)
        raise CustomException(
            msg="FAQ 提取失败，请稍后重试或联系管理员。",
            status_code=status.HTTP_502_BAD_GATEWAY,
        ) from exc
    answer = content_text(message.content)
    if _finish_reason(message) in _TRUNCATED_FINISH:
        # 撞上输出上限时正文可能是半截 JSON，也可能一个字都没有（思考吃光了预算）：
        # 两种都必须报成「截断」，否则排障会被引向提示词或模型本身
        raise _truncated_error(profile, answer)
    if not answer:
        logger.warning("FAQ 提取模型返回空内容")
        raise CustomException(
            msg="FAQ 提取返回空内容。",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    chunks, skipped, out_of_range = _faq_chunks(
        json_array(answer, msg="FAQ 提取结果不是合法的 JSON 数组。"),
        page_count=page_count,
    )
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
