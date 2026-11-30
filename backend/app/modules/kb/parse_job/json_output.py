"""模型输出里的 JSON 提取：围栏、前后解释文字与包装对象只在这里收口。

FAQ 提取要数组、建议元数据要对象，两边原本各写一份「去 ```json 围栏 → 先试整段 →
再试第一个括号到最后一个括号」的候选逻辑。提取规则在这里只留一份；**错误文案由调用方
给**——两处对外话术本来就不同（「FAQ 提取结果不是合法的 JSON 数组」/「建议元数据结果
不是合法的 JSON 对象」），共用实现不等于改话术。
"""

import json
import re
from collections.abc import Iterator
from typing import Any

from fastapi import status

from app.core.exceptions import CustomException

#: 首尾的代码围栏：模型常把 JSON 包在 ```json ... ``` 里
_JSON_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def json_array(raw: str, *, msg: str) -> list[Any]:
    """从模型输出中取出 JSON 数组：兼容围栏、前后解释文字与包装对象。

    包装对象按 ``faqs`` / ``items`` / ``data`` 三个已知键解一层——模板要求裸数组，
    但模型偶尔仍会包一层；再多猜一层就等于替模型编结构。

    Args:
        raw: 模型的原始文本输出。
        msg: 取不到数组时抛给调用方的错误文案（两处调用方话术不同）。

    Returns:
        list[Any]: 解析出的数组元素。

    Raises:
        CustomException: 所有候选都解析不出数组时，用 ``msg`` 报 502。
    """
    for payload in _candidates(raw, "[", "]"):
        if isinstance(payload, dict):
            payload = payload.get("faqs") or payload.get("items") or payload.get("data")
        if isinstance(payload, list):
            return payload
    raise CustomException(msg=msg, status_code=status.HTTP_502_BAD_GATEWAY)


def json_object(raw: str, *, msg: str) -> dict[str, Any]:
    """从模型输出中取出 JSON 对象：兼容围栏与前后解释文字。

    Args:
        raw: 模型的原始文本输出。
        msg: 取不到对象时抛给调用方的错误文案。

    Returns:
        dict[str, Any]: 解析出的对象。

    Raises:
        CustomException: 所有候选都解析不出对象时，用 ``msg`` 报 502。
    """
    for payload in _candidates(raw, "{", "}"):
        if isinstance(payload, dict):
            return payload
    raise CustomException(msg=msg, status_code=status.HTTP_502_BAD_GATEWAY)


def _candidates(raw: str, opener: str, closer: str) -> Iterator[Any]:
    """按「整段 → 第一个开括号到最后一个闭括号」的顺序产出能解析的 JSON。

    两种候选都要试：模型既可能只回裸 JSON（整段即可），也可能在前后带一句解释
    （这时整段解析失败，但括号区间能救回来）。
    """
    text = _JSON_FENCE.sub("", raw.strip()).strip()
    spans = [text]
    start, end = text.find(opener), text.rfind(closer)
    if start >= 0 and end > start:
        spans.append(text[start : end + 1])
    for span in spans:
        try:
            yield json.loads(span)
        except ValueError:
            continue
