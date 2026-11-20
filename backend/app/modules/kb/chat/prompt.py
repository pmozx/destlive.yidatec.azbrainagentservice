"""提示词组装：把「检索证据 + 合规历史 + 本轮问题」拼成模型消息。

四条口径：

1. GSI 的 ``prompt_text`` 是**业务约束**（怎么答、答什么）；格式与安全边界（怎么标注引用、
   没证据怎么办、用什么语言）落在提示词模板的发布版里，由装配层的 ``dynamic_prompt`` 中间件
   在模型调用前拼进 system。两者职责不同，因此是「拼接」而不是「二选一」。
2. 证据编号 ``[n]`` 在拼装时就定死，与 ``citations`` 一一对应；后处理只摘除越界编号，
   绝不重排——重排会让正文里的 ``[2]`` 指向另一条证据，等于篡改引用。
3. 证据与历史**各有独立字符预算**（``KB_CONTEXT_MAX_CHARS`` / ``KB_HISTORY_MAX_CHARS``）：
   共用一份预算时，长会话里的历史会把本轮证据挤出去，模型就变成「有对话无依据」。
4. 历史按「最近 ``KB_HISTORY_TURNS`` 条 + ``KB_HISTORY_MAX_CHARS`` 字」双重裁剪，从最新往旧
   累计——只按条数裁时，一条超长回答就能把本轮证据挤出上下文。且产出标准消息对象
   而非 ``{"role", "content"}`` 字典（规范 L23）。
"""

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.config.setting import settings

from ..chat_message.schema import MESSAGE_ASSISTANT
from .schema import ChatEvidence

#: 本轮 user 正文里问题段的起点：证据块在它之前（:func:`turn_text` 拼出来的就是这个形状）
QUESTION_MARKER = "问题："


def recall_block(evidences: Sequence[ChatEvidence]) -> str:
    """参考资料块：``[n] 标题`` + 切片正文，累计到字符上限即停。

    截断按「整条证据」而不是「整段文本」：半条证据既不能引用也不该占上下文，
    所以宁可少给一条，也不给一条残文。提示词与证据二判共用这一份文本——两处口径
    一旦分叉，「模型看到的」和「质检判过的」就不是同一批资料了。
    """
    budget = max(0, settings.KB_CONTEXT_MAX_CHARS)
    parts: list[str] = []
    for evidence in evidences:
        header = f"[{evidence.index}] {evidence.title}".strip()
        # 给模型的是完整切片正文；``quote`` 只是引用那一小段（截断后仍可逐字校验）
        block = f"{header}\n{evidence.content or evidence.quote}"
        if budget - len(block) <= 0:
            break
        budget -= len(block)
        parts.append(block)
    if not parts:
        return "参考资料：（本轮没有检索到可用资料）\n\n"
    return "参考资料：\n" + "\n\n".join(parts) + "\n\n"


def asked_text(text: str) -> str:
    """从一条 human 正文里取出问题本身，丢掉前面的参考资料块。

    线程预算按「对话正文」计：证据块是每轮独立的上下文，不是历史。按整条 user 消息算，
    一条 6000 字的证据就能让每一轮都判超预算，thread 于是永远在开新的（且每条都要多一次
    ``aget_state`` 探测）。

    Args:
        text: 线程或历史里的一条 human 正文。

    Returns:
        str: 问题段；没有标记（例如播种进来的纯问题）时原样返回。
    """
    _, marker, tail = text.rpartition(QUESTION_MARKER)
    return tail if marker else text


def turn_text(evidences: Sequence[ChatEvidence], question: str) -> str:
    """本轮 user 正文：资料块 + ``问题：xxx``。

    智能体路径把它作为本轮的 human 消息；空 thread 播种时，它也跟历史一起构成上下文。
    证据块只此一份，否则「模型看到的证据」会随拼装位置而变。

    Args:
        evidences: 本轮证据（编号已定死）。
        question: 本轮问题。

    Returns:
        str: 拼好的 user 正文。
    """
    return f"{recall_block(evidences)}{QUESTION_MARKER}{question.strip()}"


def history_messages(records: Sequence[tuple[str, str]]) -> list[BaseMessage]:
    """``(role, text)`` → 标准消息对象；角色→类的映射只这一处。

    按库里的常量判定，避免裸字面量 ``"assistant"`` 写错就静默降级成用户发言。

    Args:
        records: 已裁剪的 ``(role, content)`` 序列（正序）。

    Returns:
        list[BaseMessage]: 可直接放进消息体的历史。
    """
    return [AIMessage(content=text) if role == MESSAGE_ASSISTANT else HumanMessage(content=text) for role, text in records]


def history_turns(records: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """把落库消息裁剪成「最近 N 条 + 字符预算内」，并保持正序。

    先按条数取最近 N 条，再从最新往旧累计字符，超出 ``KB_HISTORY_MAX_CHARS`` 即停：
    只按条数裁时，一条超长回答就能把本轮证据挤出上下文，「先砍证据后砍历史」的口径就反了。
    用字符而非真 token：本地没有分词器，中文 1 字≈1 token，按字数算是更保守的估算。

    Args:
        records: ``(role, content)`` 序列（正序）。

    Returns:
        list[tuple[str, str]]: 仍在预算内的最近若干条（正序）。
    """
    limit = max(0, settings.KB_HISTORY_TURNS)
    if limit == 0:
        return []
    budget = max(0, settings.KB_HISTORY_MAX_CHARS)
    kept: list[tuple[str, str]] = []
    for role, text in reversed(records[-limit:]):
        cost = len(text or "")
        if cost > budget:
            break
        budget -= cost
        kept.append((role, text))
    return kept[::-1]
