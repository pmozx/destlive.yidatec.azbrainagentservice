"""FAQ 分段抽取编排：分段 → 串行调用 → 合并去重 → 进度回调。

与 :mod:`app.modules.kb.parse_job.faq_answer` 的分工：faq_answer 只回答「一段正文怎么调
一次模型」，本模块回答「一份长文档切几段、哪段做完了、失败了从哪段继续」。

为什么段级串行而不是在本层开并发池：段之间有顺序（重叠页按序去重、失败要能说清缺哪
段），并发只会把「从缺段继续」变成「从某个不确定的缺口继续」。任务内并发上限由受理
闸门（``PARSE_MAX_INFLIGHT_SUBMITS``）承担。

失败语义：段级重试 2 次仍失败就整任务失败；已完成段留在 :class:`FaqExtractionSink` 里，
调用方据此写续跑快照，重跑时带回来只补缺段——不引入「部分成功」，也不从头重来。
例外是**输出被截断**（``FaqOutputTruncated``）：那是模型行的 ``max_tokens`` 太小，
同一段同一预算重发只会再截一次，因此不重试、直接失败。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import status

from app.config.setting import settings
from app.core.agents import ModelProfile
from app.core.exceptions import CustomException
from app.core.logger import logger

from . import faq_answer
from .faq_segments import FaqSegment, merge_faq_chunks, split_faq_segments

#: 段级尝试上限：首次 + 2 次重试。一次上游抖动不该让整份文档白跑一遍。
SEGMENT_ATTEMPTS = 3


@dataclass
class FaqExtractionSink:
    """分段抽取的进度落点：失败时调用方用它写续跑快照，重跑从缺段继续。

    进度按**段号**记账（``chunks_by_segment`` 的键就是已完成段号），乱序完成也能正确
    续跑；切片与告警按段号升序摊平，产物顺序与完成顺序无关。某段确实没有问答同样记
    一个空列表——「做过但为空」与「没做过」必须分得开，否则每次续跑都白调一次。

    快照形状：``segments``（按段号升序的 ``index`` / ``chunks`` / ``warnings``）、
    ``done_indexes``、``total_segments``，与恢复时读的是同一份形状。旧台账只有
    ``chunks`` + ``done_segments``（连续完成了几段），由 :meth:`from_snapshot` 兼容读入。
    """

    chunks_by_segment: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    warnings_by_segment: dict[int, list[str]] = field(default_factory=dict)
    total_segments: int = 0

    @property
    def done_indexes(self) -> set[int]:
        """已成功完成的段号集合（含「做完了但没有问答」的段）。"""
        return set(self.chunks_by_segment)

    @property
    def chunks(self) -> list[dict[str, Any]]:
        """按段号升序摊平的切片：合并去重只认这个顺序。"""
        return [
            row
            for index in sorted(self.chunks_by_segment)
            for row in self.chunks_by_segment[index]
        ]

    @property
    def warnings(self) -> list[str]:
        """按段号升序摊平的告警。"""
        return [
            warning
            for index in sorted(self.warnings_by_segment)
            for warning in self.warnings_by_segment[index]
        ]

    def mark_done(
        self, index: int, chunks: list[dict[str, Any]], warnings: list[str]
    ) -> None:
        """记下某段的产出；空切片也是有效产出。

        Args:
            index: 段号（与 :class:`FaqSegment` 的 ``index`` 同口径，从 0 起）。
            chunks: 该段抽到的切片；没有问答时为空列表。
            warnings: 该段的提示语（页码越界、跳过条目等）。
        """
        self.chunks_by_segment[index] = chunks
        self.warnings_by_segment[index] = warnings

    def drop_beyond(self, total: int) -> int:
        """丢掉段号越界的「已完成」记录，返回丢弃条数。

        分段规则一变，旧快照里的段号就不再指向同一段正文；留着它会让缺段被当成
        已完成，静默丢内容。

        Args:
            total: 本次分段结果的总段数。
        """
        stale = [index for index in self.chunks_by_segment if index < 0 or index >= total]
        for index in stale:
            del self.chunks_by_segment[index]
            self.warnings_by_segment.pop(index, None)
        return len(stale)

    def snapshot(self) -> dict[str, Any]:
        """续跑快照：按段号记集合与每段产出，全部可 JSON 化。

        Returns:
            dict[str, Any]: ``segments`` / ``done_indexes`` / ``total_segments`` 三个键。
        """
        indexes = sorted(self.chunks_by_segment)
        return {
            "segments": [
                {
                    "index": index,
                    "chunks": self.chunks_by_segment[index],
                    "warnings": self.warnings_by_segment.get(index) or [],
                }
                for index in indexes
            ],
            "done_indexes": indexes,
            "total_segments": self.total_segments,
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any] | None) -> "FaqExtractionSink":
        """按上一轮的快照恢复进度落点；缺字段一律按「没做过」处理。

        新形状读 ``segments``；旧形状（只有 ``chunks`` + ``done_segments``）按
        「段号 0..n-1 全部完成」恢复，切片顺序不变。

        Args:
            data: 上一轮失败时写入的快照；``None`` 或空表表示从头抽取。
        """
        payload = data or {}
        records = payload.get("segments")
        if records is None:
            return cls._from_legacy(payload)
        sink = cls(total_segments=int(payload.get("total_segments") or 0))
        for record in records:
            index = record.get("index")
            if not isinstance(index, int) or index < 0:
                continue
            sink.mark_done(
                index,
                list(record.get("chunks") or []),
                list(record.get("warnings") or []),
            )
        return sink

    @classmethod
    def _from_legacy(cls, payload: dict[str, Any]) -> "FaqExtractionSink":
        """旧形状：``done_segments`` 是连续完成了几段，切片没有段归属。

        切片与告警全部记到第 0 段——摊平后与旧台账的逐条顺序一致。
        """
        done = max(int(payload.get("done_segments") or 0), 0)
        sink = cls(total_segments=int(payload.get("total_segments") or 0))
        if done:
            sink.mark_done(
                0,
                list(payload.get("chunks") or []),
                list(payload.get("warnings") or []),
            )
            for index in range(1, done):
                sink.mark_done(index, [], [])
        return sink


async def extract_faq(
    document_text: str,
    *,
    prompt_text: str,
    bone: str,
    profile: ModelProfile,
    language: str,
    page_count: int,
    sink: FaqExtractionSink,
    on_progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """分段抽取 FAQ 并合并去重，返回 ``(chunks, warnings)``。

    Args:
        document_text: 带页标记的正文（extract 步的产物）。
        prompt_text: 契约下发的业务约束原文。
        bone: 骨架正文（模板发布版，调用方已按本轮语言与页数渲染）。
        profile: 本场景的模型档案；每段独立套用同一份超时预算。
        language: 文档语言，随每段正文交给模型。
        page_count: 文档总页数（0 表示无分页信息），作为模型可回报页号的上界。
        sink: 进度落点；续跑时调用方先按上一轮快照把已完成段填进来。
        on_progress: 每完成一段回调 ``(已完成段数, 总段数)``，用于推进任务进度。

    Returns:
        ``(chunks, warnings)``：合并去重后的 FAQ 切片与分段、去重等提示语。

    Raises:
        CustomException: 正文为空、或某一轮段级重试全部失败后仍未取到内容。
    """
    segments = split_faq_segments(document_text, max_chars=settings.PARSE_FAQ_MAX_CHARS)
    if not segments:
        raise CustomException(
            msg="文档解析后无有效内容，无法提取 FAQ。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    sink.total_segments = len(segments)
    # 分段规则一变，旧快照里的段号就不再指向同一段正文：越界的一律丢弃
    dropped = sink.drop_beyond(len(segments))
    if dropped:
        logger.warning(
            "FAQ 续跑快照里有 {} 段超出当前分段结果（共 {} 段），已丢弃这些「已完成」记录",
            dropped,
            len(segments),
        )
    if sink.done_indexes:
        # 「重跑只补缺段」要在日志里可证：案卷上只看得到一次失败的 faq 行
        logger.info(
            "FAQ 分段续跑（共 {} 段）：已完成 {} 段，本次只补缺段",
            len(segments),
            len(sink.done_indexes),
        )

    for segment in segments:
        if segment.index in sink.done_indexes:
            continue
        chunks, warnings, error = await _extract_segment(
            segment,
            prompt_text=prompt_text,
            bone=bone,
            profile=profile,
            language=language,
            page_count=page_count,
        )
        if error is not None:
            # 已完成段已经落在 sink 里，调用方据此写续跑快照后原样抛出
            raise error
        sink.mark_done(segment.index, chunks, warnings)
        if on_progress is not None:
            await on_progress(len(sink.done_indexes), len(segments))

    merged, duplicates = merge_faq_chunks([sink.chunks])
    warnings = list(sink.warnings)
    if len(segments) > 1:
        warnings.append(
            f"FAQ 分段抽取共 {len(segments)} 段，已完成 {len(sink.done_indexes)} 段"
            f"（每段不超过 {settings.PARSE_FAQ_MAX_CHARS} 字符，段间重叠 1 页）。"
        )
    if duplicates:
        warnings.append(f"FAQ 分段合并时去掉 {duplicates} 条重复问题。")
    if not merged:
        raise CustomException(
            msg="FAQ 提取结果为空：未找到有效的问题与答案。",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    return merged, warnings


async def _extract_segment(
    segment: FaqSegment,
    *,
    prompt_text: str,
    bone: str,
    profile: ModelProfile,
    language: str,
    page_count: int,
) -> tuple[list[dict[str, Any]], list[str], Exception | None]:
    """调一段正文，失败按 :data:`SEGMENT_ATTEMPTS` 重试。

    输出被截断不在重试之列：预算没变，重发只会再买一次半截 JSON（或空正文）。

    Returns:
        ``(chunks, warnings, error)``：成功时 ``error`` 为 ``None``；三次都失败时
        ``chunks`` 为空、``error`` 是最后一次异常。
    """
    error: Exception | None = None
    for _ in range(SEGMENT_ATTEMPTS):
        try:
            chunks, warnings = await faq_answer.build_faq_chunks(
                segment.text,
                prompt_text=prompt_text,
                bone=bone,
                profile=profile,
                language=language,
                page_count=page_count,
            )
        except faq_answer.FaqOutputTruncated:
            raise
        except Exception as exc:  # noqa: BLE001 段级重试由本层决定，异常留到最后再抛
            error = exc
            continue
        return chunks, warnings, None
    return [], [], error
