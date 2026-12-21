"""幂等生命周期（``idempotency.IdempotencyGuard``）的纯桩测试。

不连库：预约、释放、登记都换成记录调用轨迹的桩，钉住「受理抽键算摘要、
成功登记回执、失败释放预约」的边界。
"""

import pytest

from app.modules_api.base import idempotency
from app.modules_api.base.errors import INVALID_REQUEST, SERVICE_UNAVAILABLE, ContractApiError
from app.modules_api.base.idempotency import IdempotencyGuard, Reservation
from app.utils.common_util import canonical_json_sha256

_JOB_ID = "parse-doc-100001"


def _patch_ledger(
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[tuple[str, dict[str, object] | None]],
) -> list[tuple[str, dict[str, object]]]:
    """按顺序给出预约状态（``(state, result)``），并记录 reserve / release / complete 的调用参数。"""
    events: list[tuple[str, dict[str, object]]] = []
    pending = list(outcomes)

    async def fake_reserve(**kwargs: object) -> Reservation:
        events.append(("reserve", kwargs))
        state, result = pending.pop(0)
        return Reservation(
            scope=str(kwargs["scope"]),
            biz_id=str(kwargs["biz_id"]),
            body_hash=str(kwargs["body_hash"]),
            state=state,
            result=result,
        )

    async def fake_release(**kwargs: object) -> None:
        events.append(("release", kwargs))

    async def fake_complete(**kwargs: object) -> None:
        events.append(("complete", kwargs))

    monkeypatch.setattr(idempotency, "reserve", fake_reserve)
    monkeypatch.setattr(idempotency, "release", fake_release)
    monkeypatch.setattr(idempotency, "complete", fake_complete)
    return events


async def test_enter_extracts_key_and_digests_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """受理：按幂等域取键、摘要剔除授权块时效字段，再预约。"""
    events = _patch_ledger(monkeypatch, [("new", None)])
    payload = {"job_id": _JOB_ID, "authorization": {"scope_id": "s1", "issued_at": 1, "expires_at": 2}}

    entry = await IdempotencyGuard("job").enter(payload)

    expected_digest = canonical_json_sha256(idempotency.idempotency_payload(payload))
    assert entry.biz_id == _JOB_ID
    assert entry.digest == expected_digest
    assert not entry.reservation.is_replay
    assert events == [
        (
            "reserve",
            {
                "scope": "job",
                "biz_id": _JOB_ID,
                "body_hash": expected_digest,
                "store_unavailable_code": None,
            },
        )
    ]


async def test_enter_honors_custom_extractor_and_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """批量接口等特化场景：自定义幂等键抽取与摘要前变换完全接管默认口径。"""
    events = _patch_ledger(monkeypatch, [("new", None)])
    payload = {"job_id": _JOB_ID, "file_url": "http://example.invalid/a.wav"}
    guard = IdempotencyGuard(
        "job",
        extract_id=lambda raw: str(raw["job_id"]) if isinstance(raw, dict) else None,
        digest_payload=lambda raw: {"job_id": raw["job_id"]} if isinstance(raw, dict) else raw,
    )

    entry = await guard.enter(payload)

    assert entry.biz_id == _JOB_ID
    assert entry.digest == canonical_json_sha256({"job_id": _JOB_ID})
    assert events[0][0] == "reserve"


async def test_enter_rejects_missing_idempotency_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺幂等键：400 直接拒绝，不去碰台账。"""
    events = _patch_ledger(monkeypatch, [])

    with pytest.raises(ContractApiError) as exc_info:
        await IdempotencyGuard("job").enter({"doc_id": "doc-001"})

    assert exc_info.value.code == INVALID_REQUEST
    assert "job_id" in exc_info.value.message
    assert events == []


async def test_enter_revalidates_replay_when_business_row_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """回放前存活校验失败：作废旧台账后重新预约，返回新预约。"""
    events = _patch_ledger(monkeypatch, [("replay", {"status_code": 202, "body": {}}), ("new", None)])

    async def missing(_biz_id: str) -> bool:
        return False

    guard = IdempotencyGuard("job", verify_existing=missing)
    entry = await guard.enter({"job_id": _JOB_ID})

    assert not entry.reservation.is_replay
    assert [name for name, _ in events] == ["reserve", "release", "reserve"]


async def test_abandon_releases_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    """异常路径：按受理记录里的键与摘要释放预约。"""
    events = _patch_ledger(monkeypatch, [("new", None)])
    guard = IdempotencyGuard("job")
    entry = await guard.enter({"job_id": _JOB_ID})

    await guard.abandon(entry)

    assert events[1] == ("release", {"scope": "job", "biz_id": _JOB_ID, "body_hash": entry.digest})


async def test_settle_success_registers_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """成功退出：登记回执，删除类带墓碑标记。"""
    events = _patch_ledger(monkeypatch, [("new", None)])
    guard = IdempotencyGuard("job")
    entry = await guard.enter({"job_id": _JOB_ID})
    result = {"status_code": 202, "body": {"status": "queued"}}

    await guard.settle(entry, result=result, failed=False, tombstone=True)

    assert events[1] == (
        "complete",
        {"scope": "job", "biz_id": _JOB_ID, "body_hash": entry.digest, "result": result, "tombstone": True},
    )


async def test_settle_releases_when_failed_or_result_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败退出或没有可登记的结果：释放预约，不写回执。"""
    events = _patch_ledger(monkeypatch, [("new", None), ("new", None)])
    guard = IdempotencyGuard("job")
    first = await guard.enter({"job_id": _JOB_ID})
    second = await guard.enter({"job_id": _JOB_ID})

    await guard.settle(first, result={"status_code": 200, "body": {}}, failed=True)
    await guard.settle(second, result=None, failed=False)

    releases = [kwargs for name, kwargs in events if name == "release"]
    assert releases == [
        {"scope": "job", "biz_id": _JOB_ID, "body_hash": first.digest},
        {"scope": "job", "biz_id": _JOB_ID, "body_hash": second.digest},
    ]
    assert not any(name == "complete" for name, _ in events)


async def test_enter_forwards_store_unavailable_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """特化台账不可用码：Guard 受理时原样透传给预约。"""
    events = _patch_ledger(monkeypatch, [("new", None)])
    guard = IdempotencyGuard("request", store_unavailable_code=SERVICE_UNAVAILABLE)

    entry = await guard.enter({"request_id": "req-1"})

    assert events[0] == (
        "reserve",
        {
            "scope": "request",
            "biz_id": "req-1",
            "body_hash": entry.digest,
            "store_unavailable_code": SERVICE_UNAVAILABLE,
        },
    )
