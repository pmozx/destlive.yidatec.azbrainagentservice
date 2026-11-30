"""content_hash 固定序列化口径：逐条对齐 04 确认单 v1.2 的 A–F 向量。

这些向量是双方对接的唯一判据（GSI 侧跑 ``java/ContentHashGoldenCheck.java``，输出
``ALL PASS`` 才算一致）。四条容易踩的口径都钉在这里：中文不转义、缺省键输出 ``null``
不省略、按 ``seq`` 排序、页码与 ``chunk_id`` 不参与。改 ``ENTRY_HASH_FIELDS`` 或序列化
参数会让向量全红——这正是要拦住的事。
"""

import hashlib
import json

import pytest

from app.modules.kb.publication.schema import ENTRY_HASH_FIELDS, canonical_content_hash

#: A 契约示例最小集：请求里带页码，但它们不进摘要
_CASE_A = [
    {
        "seq": 1,
        "heading": "VPN 申请流程",
        "content": "在服务台提交 VPN 申请，由负责人审核后开通账号。",
        "page_from": 1,
        "page_to": 1,
    }
]

_VECTORS = [
    (
        "A-minimal",
        _CASE_A,
        "sha256:fee259878a99e26345a9c75dcc47e4cc87bed977211809143847ecfb51620e12",
    ),
    (
        "B-heading-missing",
        [{"seq": 1, "content": "重置密码：在自助门户提交工单，5 分钟内生效。"}],
        "sha256:86e0ae60d0e1257c6a0543a9d9c4c22b6a82375b16e93a2ce49406ee357159ae",
    ),
    (
        "C-input-order-reversed",
        [
            {"seq": 2, "heading": "二", "content": "第二段。"},
            {"seq": 1, "heading": "一", "content": "第一段。"},
        ],
        "sha256:45dc1d78f73cb0a002b92380504911596b350e58166dfa7ed04ffc8b611d3e14",
    ),
    (
        "D-explicit-null",
        [{"seq": 1, "heading": None, "content": "无小标题正文。"}],
        "sha256:406b37a8a3a826beee615fe908600e228adb0580167583cbfc282391773e58d2",
    ),
    (
        "E-page-and-chunk-id-ignored",
        [
            {
                "chunk_id": "rec-demo-001:1",
                "seq": 1,
                "heading": "VPN 申请流程",
                "content": "在服务台提交 VPN 申请，由负责人审核后开通账号。",
                "page_from": 9,
                "page_to": 9,
            }
        ],
        # 与 A 完全相同：页码从 1 改成 9、多传 chunk_id 都不影响
        "sha256:fee259878a99e26345a9c75dcc47e4cc87bed977211809143847ecfb51620e12",
    ),
    (
        "F-empty-set",
        [],
        "sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
]


def test_hash_fields_are_seq_heading_content() -> None:
    """参与字段只有三个：页码是参考信息，chunk_id 由 AI 分配、提交前拿不到。"""
    assert ENTRY_HASH_FIELDS == ("seq", "heading", "content")


@pytest.mark.parametrize(("_name", "chunks", "expected"), _VECTORS, ids=[row[0] for row in _VECTORS])
def test_contract_vectors(_name: str, chunks: list[dict], expected: str) -> None:
    """A–F 向量与确认单逐字节一致（含中文原样输出、null 不省略、按 seq 排序）。"""
    assert canonical_content_hash(chunks) == expected


def test_non_ascii_is_not_escaped() -> None:
    """G 反例：把中文转义成 ``\\uXXXX`` 会得到另一个摘要，命中即口径不一致。"""
    rows = [{name: chunk.get(name) for name in ENTRY_HASH_FIELDS} for chunk in _CASE_A]
    escaped = json.dumps(rows, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    wrong = "sha256:" + hashlib.sha256(escaped.encode("utf-8")).hexdigest()

    assert wrong == "sha256:c2ff4a9c57b1a8992cf22ac2773c130b817bb955eb0ebc4e88e6fb38ac31b239"
    assert canonical_content_hash(_CASE_A) != wrong
