"""重复治理出参投影（#16 / D06 / #17 / #18 / #19）：契约模型当闸门的三条行为。

投影仍由领域层 ``dup_result.schema`` 产出，契约层只声明形状并用 ``model_validate`` 收口。
这里钉住三件事：

1. 领域投影多写的内部键不会漏进响应；
2. 条件字段（``subtitle`` / ``full_text`` / ``chunk_id`` / ``source_seq``）没给就整键消失，
   而显式给 ``null`` 的 ``next_cursor`` 仍然保留——调用方靠 null 判断分页结束，
   「缺键」与「null」不是一回事；
3. 缺必填键当场报错，而不是补个空值当成功发出去。
"""

import pytest
from pydantic import ValidationError

from app.modules_api.kb.duplicate.schema import (
    DuplicateCheckResponse,
    DuplicateGroupsResponse,
)

_RESOURCE = {
    "resource_type": "document",
    "resource_id": "doc-001",
    "record_id": "record-001",
    "content_hash": "sha256:content-001",
    "publication_ids": ["pub-001"],
    "entry_mode": "manual",
}


def _hit(**overrides: object) -> dict[str, object]:
    """一条领域层投影出来的检测项（``DuplicateHit.to_payload`` 的形状）。"""
    payload: dict[str, object] = {
        "hit_id": "hit-1",
        "hit_kind": "doc",
        "resource": dict(_RESOURCE),
        "title": "VPN申请",
        "snippet": "通过服务台提交申请",
        "similarity": 0.91,
        "reason": "标题相近，申请步骤重合。",
    }
    payload.update(overrides)
    return payload


def test_stray_key_from_domain_is_dropped() -> None:
    """领域层的内部键不因为多写一个键就漏进契约。"""
    response = DuplicateCheckResponse.model_validate(
        {
            "request_id": "req-1",
            "is_duplicate": True,
            "similarity": 0.91,
            "score_profile": "gsi-duplicate-v1",
            "matches": [_hit(content_digest="internal-only")],
        }
    )
    dumped = response.model_dump(mode="json", exclude_unset=True)
    assert "content_digest" not in dumped["matches"][0]
    assert dumped["matches"][0]["hit_id"] == "hit-1"


def test_conditional_fields_absent_but_explicit_null_kept() -> None:
    """未给的条件字段整键消失；``next_cursor`` 显式 null 必须保留。"""
    page = DuplicateGroupsResponse.model_validate(
        {
            "request_id": "req-2",
            "result_id": "dup-result-1",
            "expires_at": "2026-10-28T10:30:00+08:00",
            "score_profile": "gsi-duplicate-v1",
            "groups": [
                {
                    "group_id": "dup-group-1",
                    "kind": "doc_similar",
                    "title": "VPN申请",
                    "similarity": 0.91,
                    "score_method": "title_similarity_v1",
                    "reason": "两篇文档标题相近。",
                    "items": [_hit(), _hit(hit_id="hit-2")],
                    "suggested_keep_id": "hit-1",
                }
            ],
            "next_cursor": None,
            "total_groups": 1,
            "coverage": {
                "requested_resources": 2,
                "evaluated_resources": 2,
                "complete": True,
            },
        }
    )
    dumped = page.model_dump(mode="json", exclude_unset=True)
    assert dumped["next_cursor"] is None
    item = dumped["groups"][0]["items"][0]
    assert "subtitle" not in item
    assert "full_text" not in item
    assert "chunk_id" not in item
    assert "source_seq" not in item


def test_missing_required_key_raises() -> None:
    """闸门不是「补空值」：缺 ``score_profile`` 直接报错，免得残缺响应被当成成功。"""
    with pytest.raises(ValidationError):
        DuplicateCheckResponse.model_validate(
            {
                "request_id": "req-3",
                "is_duplicate": False,
                "similarity": 0.0,
                "matches": [],
            }
        )
