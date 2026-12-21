"""``POST /v1/tickets/cti/match`` 幂等适配 HTTP 最高 seam 测试（不连库）。

自签五头走真实验签依赖链与真实审计组装（落库派发换成收集），内存 nonce 与内存幂等台账替身，
可控时钟同时驱动 5 分钟回放窗口判定与台账 ``expires_at`` 计算。覆盖首次登记与 90 天保留期、
窗口内回放（键序 / 空白不敏感）、超窗重算并刷新回执、异正文冲突（窗口内与超窗后）、处理中、
失败释放后重试、401 不触碰台账、回执写失败只告警仍 200、台账不可用 503 失败关闭与清理后按新请求。
"""

import copy
import json
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.config.setting import settings
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.system.idempotency.crud import STATUS_PROCESSING, STATUS_SUCCEEDED
from app.modules_api.base import deps as deps_module
from app.modules_api.base.errors import (
    CATALOG_UNAVAILABLE,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    UNAUTHORIZED,
)
from app.modules_api.base.idempotency import SCOPE_REQUEST, purge_expired
from app.modules_api.cti.cti_match import idempotency as cti_idempotency_module
from app.modules_api.cti.cti_match.idempotency import CONFLICT_MESSAGE
from app.utils.common_util import canonical_json_sha256
from tests.modules_api.cti.cti_support import (
    CATALOG_UNAVAILABLE_MESSAGE,
    CTI_SUMMARY,
    INVALID_PARAMETERS_MESSAGE,
    PROBLEM,
    REQUEST_ID,
    MemoryNonceStore,
    RecordingLogger,
    assert_audit_omits,
    assert_catalog_unavailable,
    assert_contract_error,
    catalog_items,
    capture_audits,
    configure_cti_settings,
    encode_body,
    expected_matches,
    install_cti_clock,
    install_idempotency_ledger,
    load_catalog,
    payload,
    post,
    redacted_payload_body,
    signed_headers,
)

#: 处理中场景的固定对外文案（评审口径逐字一致）
_PROCESSING_MESSAGE = "请求编号正在处理中，请使用新的请求编号"


@pytest.fixture(autouse=True)
def _cti_idempotency_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离 CTI 目录快照、契约配置与内存 nonce 台账；幂等台账由各用例显式装配。"""
    catalog_module.reset_cti_catalog_cache()
    configure_cti_settings(monkeypatch)
    monkeypatch.setattr(deps_module, "nonce_store", MemoryNonceStore())
    yield
    catalog_module.reset_cti_catalog_cache()


def _digest(request_id: str = REQUEST_ID, problem: str = PROBLEM) -> str:
    """CTI 幂等摘要：``{request_id, problem}`` 规范化 JSON 的 SHA-256。"""
    return canonical_json_sha256({"request_id": request_id, "problem": problem})


def _expected_body(matches: list[dict[str, object]] | None = None) -> dict[str, object]:
    """契约成功响应体：默认标准三条目录上 ``PROBLEM`` 的结果。"""
    return {
        "request_id": REQUEST_ID,
        "matches": expected_matches() if matches is None else matches,
    }


async def test_cti_first_success_writes_receipt_row_with_retention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首次成功立即登记回执：scope/biz_id/body_hash/result_ref/expires_at 与 90 天保留期。"""
    await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)

    response = await post(encode_body(payload()))

    expected_body = _expected_body()
    assert response.status_code == 200
    assert response.json() == expected_body
    assert response.headers.get("X-Idempotent-Replay") is None
    assert ledger.reserve_calls[0] == {
        "scope": SCOPE_REQUEST,
        "biz_id": REQUEST_ID,
        "body_hash": _digest(),
        "ttl_days": 90,
    }
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.scope == SCOPE_REQUEST
    assert row.biz_id == REQUEST_ID
    assert row.body_hash == _digest()
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {
        "status_code": 200,
        "body": expected_body,
        "first_success_at": clock.current_ms,
    }
    assert len(str(row.result_ref["first_success_at"])) == 13
    assert row.expires_at == clock.now_datetime() + timedelta(days=90)
    assert ledger.complete_calls[-1]["ttl_days"] == 90
    assert len(captured) == 1
    assert captured[0]["status"] == 0
    assert captured[0]["response_json"] == expected_body
    assert_audit_omits(captured[0], PROBLEM)


async def test_cti_receipt_retention_uses_cti_retention_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回执保留期取 ``CTI_IDEMPOTENCY_RETENTION_DAYS``，不沿用基座 ``CONTRACT_IDEMPOTENCY_TTL_DAYS``。"""
    await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)
    monkeypatch.setattr(settings, "CTI_IDEMPOTENCY_RETENTION_DAYS", 7)
    monkeypatch.setattr(settings, "CONTRACT_IDEMPOTENCY_TTL_DAYS", 13)

    response = await post(encode_body(payload()))

    assert response.status_code == 200
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.expires_at == clock.now_datetime() + timedelta(days=7)
    assert ledger.reserve_calls[0]["ttl_days"] == 7
    assert ledger.complete_calls[-1]["ttl_days"] == 7


async def test_cti_replay_within_window_returns_first_body_without_rewriting_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """窗口内（含恰好 +300_000ms）同正文回放：键序与空白不敏感，不调用嵌入、不重写回执。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)

    first = await post(encode_body(payload()))
    assert first.status_code == 200
    assert first.headers.get("X-Idempotent-Replay") is None
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    receipt_before = copy.deepcopy(row.result_ref)
    expires_before = row.expires_at

    clock.advance_ms(300_000)
    reordered_body = json.dumps(
        {"problem": PROBLEM, "request_id": REQUEST_ID},
        ensure_ascii=False,
        indent=2,
    ).encode()
    replayed = await post(reordered_body)

    assert replayed.status_code == 200
    assert replayed.headers.get("X-Idempotent-Replay") == "true"
    assert replayed.json() == first.json() == _expected_body()
    assert stub.embed_query_calls == [PROBLEM]
    assert len(ledger.complete_calls) == 1
    assert len(ledger.release_calls) == 0
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.result_ref == receipt_before
    assert row.expires_at == expires_before
    assert len(captured) == 2
    replay_record = captured[1]
    assert replay_record["status"] == 0
    assert replay_record["response_code"] == 200
    assert replay_record["response_json"] == _expected_body()
    assert replay_record["request_payload"] == {"body": redacted_payload_body()}
    assert_audit_omits(replay_record, PROBLEM)


async def test_cti_recompute_after_window_overwrites_receipt_and_resets_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超过 5 分钟（记录未清理）按当前快照重算并覆盖回执，刷新 first_success_at 与保留期。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)

    first = await post(encode_body(payload()))
    assert first.status_code == 200
    old_receipt = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].result_ref
    old_first_success_at = old_receipt["first_success_at"]
    assert old_first_success_at == clock.current_ms

    # 恰好 +300_000ms（≤ 窗口）仍回放，不重算
    clock.advance_ms(300_000)
    at_boundary = await post(encode_body(payload()))
    assert at_boundary.status_code == 200
    assert at_boundary.headers.get("X-Idempotent-Replay") == "true"
    assert at_boundary.json() == first.json()

    # 再 +1ms 超窗：按当前快照重算并覆盖回执
    clock.advance_ms(1)
    stub.query_vectors = lambda _text: [0.0, 1.0]
    recomputed = await post(encode_body(payload()))

    expected_recomputed = _expected_body(
        [{"info_id": "003", "percent": 100}, {"info_id": "002", "percent": 80}]
    )
    assert recomputed.status_code == 200
    assert recomputed.headers.get("X-Idempotent-Replay") is None
    assert recomputed.json() == expected_recomputed
    assert stub.embed_query_calls == [PROBLEM, PROBLEM]
    assert len(ledger.complete_calls) == 2
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {
        "status_code": 200,
        "body": expected_recomputed,
        "first_success_at": clock.current_ms,
    }
    assert row.result_ref["first_success_at"] > old_first_success_at
    assert row.expires_at == clock.now_datetime() + timedelta(days=90)


async def test_cti_different_body_same_request_id_conflicts_within_and_after_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同编号异正文（含 problem 末尾多一个空格）：窗口内与超窗后均 400 INVALID_REQUEST，不改回执。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)

    first = await post(encode_body(payload()))
    assert first.status_code == 200
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    receipt_before = copy.deepcopy(row.result_ref)
    expires_before = row.expires_at

    for advance_ms in (0, 300_001):
        clock.advance_ms(advance_ms)
        before = len(captured)
        response = await post(encode_body(payload(problem=PROBLEM + " ")))
        assert_contract_error(
            response,
            status_code=400,
            code=INVALID_REQUEST,
            message=CONFLICT_MESSAGE,
            retryable=False,
            request_id=REQUEST_ID,
        )
        assert len(captured) == before + 1
        record = captured[-1]
        assert record["status"] == 1
        assert record["response_code"] == 400
        assert record["description"] == f"{CTI_SUMMARY} | {CONFLICT_MESSAGE}"
        assert record["request_payload"] == {"body": redacted_payload_body()}
        assert_audit_omits(record, PROBLEM)

    assert stub.embed_query_calls == [PROBLEM]
    assert len(ledger.complete_calls) == 1
    assert len(ledger.release_calls) == 0
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.result_ref == receipt_before
    assert row.expires_at == expires_before


async def test_cti_processing_request_id_returns_400_with_processing_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同编号仍在处理中：400 INVALID_REQUEST 与固定文案，不重算、不改台账、不释放。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    ledger.seed_processing(scope=SCOPE_REQUEST, biz_id=REQUEST_ID, body_hash=_digest())

    response = await post(encode_body(payload()))

    assert_contract_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        message=_PROCESSING_MESSAGE,
        retryable=False,
        request_id=REQUEST_ID,
    )
    assert stub.embed_query_calls == []
    assert ledger.complete_calls == []
    assert ledger.release_calls == []
    assert ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_PROCESSING
    record = captured[-1]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{CTI_SUMMARY} | {_PROCESSING_MESSAGE}"
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_audit_omits(record, PROBLEM)


async def test_cti_validation_failure_releases_reservation_and_allows_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """业务校验失败（problem 空白）：释放预约、不留下回执，同编号重试按首次处理并成功。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)

    rejected = await post(encode_body(payload(problem="   ")))

    assert_contract_error(
        rejected,
        status_code=400,
        code=INVALID_REQUEST,
        message=INVALID_PARAMETERS_MESSAGE,
        retryable=False,
        request_id=REQUEST_ID,
    )
    assert (SCOPE_REQUEST, REQUEST_ID) not in ledger.rows
    assert len(ledger.release_calls) == 1
    assert ledger.complete_calls == []
    assert stub.embed_query_calls == []

    retried = await post(encode_body(payload()))

    assert retried.status_code == 200
    assert retried.headers.get("X-Idempotent-Replay") is None
    assert retried.json() == _expected_body()
    assert stub.embed_query_calls == [PROBLEM]
    assert ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED


async def test_cti_embedding_failure_releases_reservation_and_allows_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首次匹配因嵌入失败落 503：释放预约、不留回执，同编号重试按首次处理。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    stub.query_error = RuntimeError(f"嵌入异常-{PROBLEM}")

    failed = await post(encode_body(payload()))

    assert_catalog_unavailable(failed)
    assert PROBLEM not in failed.text
    assert (SCOPE_REQUEST, REQUEST_ID) not in ledger.rows
    assert len(ledger.release_calls) == 1
    assert ledger.complete_calls == []
    assert stub.embed_query_calls == [PROBLEM]
    assert_audit_omits(captured[-1], PROBLEM)

    stub.query_error = None
    retried = await post(encode_body(payload()))

    assert retried.status_code == 200
    assert retried.headers.get("X-Idempotent-Replay") is None
    assert retried.json() == _expected_body()
    assert stub.embed_query_calls == [PROBLEM, PROBLEM]
    assert ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED


async def test_cti_timeout_failure_releases_reservation_and_allows_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首次匹配超时落 503：释放预约、不留回执，恢复预算后同编号重试按首次处理。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    stub.query_delay = 5.0
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 0.05)

    timed_out = await post(encode_body(payload()))

    assert_catalog_unavailable(timed_out)
    assert (SCOPE_REQUEST, REQUEST_ID) not in ledger.rows
    assert len(ledger.release_calls) == 1
    assert ledger.complete_calls == []

    stub.query_delay = 0.0
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 2.5)
    retried = await post(encode_body(payload()))

    assert retried.status_code == 200
    assert retried.headers.get("X-Idempotent-Replay") is None
    assert retried.json() == _expected_body()
    assert stub.embed_query_calls == [PROBLEM, PROBLEM]
    assert ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED


async def test_cti_signature_failure_does_not_touch_idempotency_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验签 401 发生在幂等依赖之前：不预约、不写台账、不释放；随后合法请求按首次处理。"""
    await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    body = encode_body(payload())

    rejected = await post(body, headers=signed_headers(body, secret="wrong-secret"))

    assert_contract_error(
        rejected,
        status_code=401,
        code=UNAUTHORIZED,
        message="服务签名认证失败，请检查签名、时间戳和 nonce。",
        retryable=False,
        request_id=REQUEST_ID,
    )
    assert ledger.rows == {}
    assert ledger.reserve_calls == []
    assert ledger.complete_calls == []
    assert ledger.release_calls == []

    accepted = await post(body)

    assert accepted.status_code == 200
    assert accepted.headers.get("X-Idempotent-Replay") is None
    assert ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED


async def test_cti_receipt_write_failure_warns_but_returns_200_and_releases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功但回执写失败：只告警、仍返回 200 成功响应，并释放预约不留下可回放回执。"""
    await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    ledger.complete_error = SQLAlchemyError("幂等台账写入失败")
    logs = RecordingLogger()
    monkeypatch.setattr(cti_idempotency_module, "logger", logs)

    response = await post(encode_body(payload()))

    expected_body = _expected_body()
    assert response.status_code == 200
    assert response.json() == expected_body
    assert response.headers.get("X-Idempotent-Replay") is None
    assert len(ledger.complete_calls) == 1
    assert (SCOPE_REQUEST, REQUEST_ID) not in ledger.rows
    assert len(ledger.release_calls) == 1
    warning_lines = [line for line in logs.records if "回执登记失败" in line]
    assert len(warning_lines) == 1
    assert f"request_id={REQUEST_ID}" in warning_lines[0]
    assert "error_type=SQLAlchemyError" in warning_lines[0]
    assert all(PROBLEM not in line for line in logs.records)
    assert len(captured) == 1
    assert captured[0]["status"] == 0
    assert captured[0]["response_json"] == expected_body
    assert_audit_omits(captured[0], PROBLEM)


async def test_cti_ledger_unavailable_fails_closed_with_503_catalog_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """幂等台账 DB 不可用：失败关闭为 503 CATALOG_UNAVAILABLE（不出现 INTERNAL_ERROR）。"""
    await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    ledger = install_idempotency_ledger(monkeypatch)
    install_cti_clock(monkeypatch, ledger)
    ledger.reserve_error = SQLAlchemyError("幂等台账不可用")

    response = await post(encode_body(payload()))

    data = assert_catalog_unavailable(response)
    assert data["error"]["code"] == CATALOG_UNAVAILABLE
    assert data["error"]["code"] != INTERNAL_ERROR
    assert "幂等台账" not in response.text
    assert PROBLEM not in response.text
    assert ledger.rows == {}
    assert ledger.complete_calls == []
    assert ledger.release_calls == []
    record = captured[-1]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert record["security_check"]["failure_code"] == CATALOG_UNAVAILABLE
    assert_audit_omits(record, PROBLEM)


async def test_cti_purged_record_treats_same_request_id_as_new_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保留期到期并被清理后：同编号（即使换了正文）按新请求处理并写入新回执。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    ledger = install_idempotency_ledger(monkeypatch)
    clock = install_cti_clock(monkeypatch, ledger)

    first = await post(encode_body(payload()))
    assert first.status_code == 200
    assert len(ledger.rows) == 1

    clock.advance_ms(90 * 24 * 60 * 60 * 1000 + 1)
    removed = await purge_expired()

    assert removed == 1
    assert ledger.rows == {}

    new_problem = "账号密码无法重置"
    stub.query_vectors = lambda _text: [0.0, 1.0]
    restored = await post(encode_body(payload(problem=new_problem)))

    expected_body = _expected_body(
        [{"info_id": "003", "percent": 100}, {"info_id": "002", "percent": 80}]
    )
    assert restored.status_code == 200
    assert restored.headers.get("X-Idempotent-Replay") is None
    assert restored.json() == expected_body
    assert stub.embed_query_calls == [PROBLEM, new_problem]
    row = ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.body_hash == _digest(problem=new_problem)
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {
        "status_code": 200,
        "body": expected_body,
        "first_success_at": clock.current_ms,
    }
    assert row.expires_at == clock.now_datetime() + timedelta(days=90)
