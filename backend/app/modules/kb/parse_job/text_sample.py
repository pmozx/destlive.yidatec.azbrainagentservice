"""建议元数据的正文采样：在字符预算内保住全文结构，而不是只砍开头。

为什么不前缀截断：旧口径把 300 页文档压成开头 6000 字再交给模型，
标题、摘要、标签于是只描述开头，中后段的主题完全不可见——文档明明已经全量解析了。截断还配一条
「仅使用前 N 字符」的告警，把正常行为写进用户的告警列表。

口径：

1. **先剥页标记**：``<<<PAGE n>>>`` 是分片定位用的内部记号，模型看见只会照抄进标题；剥标记
   与预算无关，短文档也剥；
2. **结构优先**：按 Markdown 标题切节，整节取「标题 + 首段」；整节装不下时至少保住标题，
   宁可不带正文也要让模型看见骨架；
3. **两头先满足**：节的先后按「离文档两端多远」排，开头与结尾先被采样，中段让位——摘要要
   覆盖全篇，只喂开头等于只写前几章；
4. **预算有余再补正文**：已选章节的后续段落按同样的距离顺序补进来，装不下就截在这一段的
   中途，不影响其它章节；
5. **只记日志不告警**：采样长度、原始长度与预算写 ``logger.info``，不产出用户可见告警。

纯文本、同步、不调模型：调用方拿到结果后自己决定送给谁（见
:func:`app.modules.kb.parse_job.pipeline.suggest_metadata`）。
"""

import re
from dataclasses import dataclass, field

from .page_marks import strip_markers

#: Markdown 标题行（MinerU 版面还原后的正文用 ``#`` 表示标题）
_HEADING = re.compile(r"^#{1,6}\s+\S")

#: 两段之间确有跳接时插的标记：让模型知道这里不连续，别把两段当上下文接
_ELISION = "……（中间内容按结构采样省略）……"

#: 段间空行（拼接时按每段两个换行计费，免得拼完超预算）
_JOIN = "\n\n"


@dataclass
class _Section:
    """一节：标题行（文档开头到第一个标题之前算第 0 节，没有标题）+ 其后的自然段。"""

    heading: str = ""
    paras: list[str] = field(default_factory=list)


def sample_document(text: str, budget: int) -> str:
    """在 ``budget`` 字符内按结构采样正文；结果不含页标记，长度不超过预算。

    Args:
        text: 已归一化的文档正文，可能含 ``<<<PAGE n>>>`` 页标记。
        budget: 送给模型的字符预算；``<= 0`` 视为「什么都不送」。

    Returns:
        str: 采样后的正文。原文本就没超预算时只剥标记、不删内容。
    """
    clean, _ = strip_markers(text or "")
    if budget <= 0:
        return ""
    if len(clean) <= budget:
        return clean

    sections = _sections(clean)
    if len(sections) <= 1 and not sections[0].heading:
        # 通篇没有标题：没有结构可保，退回头尾两截（结尾同样有信息量）
        return _head_and_tail(clean, budget)

    order = sorted(range(len(sections)), key=lambda index: (_distance(index, len(sections)), index))
    chosen: dict[int, list[str]] = {}
    used = 0

    def fits(piece: str) -> bool:
        """这段还能不能塞进预算（含它前面那个空行）。"""
        return used + len(piece) + len(_JOIN) <= budget

    def take(index: int, piece: str) -> None:
        nonlocal used
        chosen.setdefault(index, []).append(piece)
        used += len(piece) + len(_JOIN)

    for index in order:
        section = sections[index]
        first = section.paras[0] if section.paras else ""
        whole = _JOIN.join(part for part in (section.heading, first) if part)
        if whole and fits(whole):
            take(index, whole)
        elif section.heading and fits(section.heading):
            take(index, section.heading)

    for index in order:
        if index not in chosen:
            continue
        for para in sections[index].paras[1:]:
            spare = budget - used - len(_JOIN)
            if spare <= 0:
                break
            if len(para) <= spare:
                take(index, para)
                continue
            take(index, para[:spare])
            break

    sampled = _join(chosen)
    if not sampled:
        return _head_and_tail(clean, budget)
    if len(sampled) > budget:
        # 跳接标记没计入预算（取多少节事先算不到），超了就再干一刀，硬保证不超预算
        return _head_and_tail(sampled, budget)
    return sampled


def _sections(text: str) -> list[_Section]:
    """按标题行切节：空行分自然段，第一个标题之前的内容算第 0 节。"""
    sections = [_Section()]
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            sections[-1].paras.append(_JOIN.join(buffer).strip())
            buffer.clear()

    for line in text.splitlines():
        if _HEADING.match(line):
            flush()
            sections.append(_Section(heading=line.strip()))
            continue
        if line.strip():
            buffer.append(line.rstrip())
            continue
        flush()
    flush()
    return [item for item in sections if item.heading or item.paras]


def _distance(index: int, total: int) -> int:
    """离文档近端的距离：0 表示最靠边（第一节或最后一节），因此先被采样。"""
    return min(index, total - 1 - index)


def _join(chosen: dict[int, list[str]]) -> str:
    """按原文顺序拼接被选中的片段；两个片段之间确实跳过了章节时插入省略标记。"""
    parts: list[str] = []
    previous: int | None = None
    for index in sorted(chosen):
        if parts and previous is not None and index - previous > 1:
            parts.append(_ELISION)
        parts.append(_JOIN.join(chosen[index]))
        previous = index
    return _JOIN.join(parts)


def _head_and_tail(text: str, budget: int) -> str:
    """无结构可依时的兜底：开头约 2/3、结尾约 1/3，中间留省略标记。"""
    if len(text) <= budget:
        return text
    slot = budget - len(_ELISION) - 2 * len(_JOIN)
    if slot <= 0:
        return text[:budget]
    head = slot - slot // 3
    tail = slot // 3
    if tail <= 0:
        return text[:budget]
    return f"{text[:head]}{_JOIN}{_ELISION}{_JOIN}{text[-tail:]}"
