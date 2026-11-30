"""模型输出里的 JSON 提取：围栏、前后解释文字与包装对象只在这里收口。"""

import pytest

from app.core.exceptions import CustomException
from app.modules.kb.parse_job.json_output import json_array, json_object


def test_json_array_unwraps_fenced_payload_with_surrounding_prose() -> None:
    """截掉 ```json 围栏与前后解释文字后取数组：模型几乎不会只回一个裸 JSON。"""
    raw = '好的，以下是提取结果：\n```json\n[{"question": "问题一"}, {"question": "问题二"}]\n```\n共两条。'

    assert json_array(raw, msg="FAQ 提取结果不是合法的 JSON 数组。") == [
        {"question": "问题一"},
        {"question": "问题二"},
    ]


@pytest.mark.parametrize("wrapper", ["faqs", "items", "data"])
def test_json_array_unwraps_one_known_wrapper_key(wrapper: str) -> None:
    """模板要求裸数组，模型偶尔包一层：只认 faqs / items / data 三个已知键。"""
    raw = '{"' + wrapper + '": [{"question": "问题一"}]}'

    assert json_array(raw, msg="FAQ 提取结果不是合法的 JSON 数组。") == [{"question": "问题一"}]


def test_json_object_reads_a_bare_object() -> None:
    """建议元数据要的是对象：裸 JSON 对象原样返回，不做字段校验（校验在调用方）。"""
    raw = '{"title": "VPN 申请操作手册", "tags": ["VPN"]}'

    assert json_object(raw, msg="建议元数据结果不是合法的 JSON 对象。") == {
        "title": "VPN 申请操作手册",
        "tags": ["VPN"],
    }


@pytest.mark.parametrize(
    ("reader", "raw", "msg"),
    [
        (json_array, "抱歉，我无法提取。", "FAQ 提取结果不是合法的 JSON 数组。"),
        (json_object, "[1, 2, 3]", "建议元数据结果不是合法的 JSON 对象。"),
    ],
)
def test_unparseable_output_raises_the_callers_message(reader, raw: str, msg: str) -> None:
    """取不到目标结构时用调用方给的文案报 502：两处对外话术不同，实现不替它们统一。"""
    with pytest.raises(CustomException) as exc_info:
        reader(raw, msg=msg)

    assert exc_info.value.msg == msg
    assert exc_info.value.status_code == 502
