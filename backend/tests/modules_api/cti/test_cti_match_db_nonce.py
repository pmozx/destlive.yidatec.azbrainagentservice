"""``POST /v1/tickets/cti/match`` 真实 nonce 防重放台账端到端测试（``@requires_db``）。

与 ``test_cti_match_endpoint.py`` 的差别：不替换 ``deps.nonce_store``（也不替换幂等台账服务），
走真实 ``sbp_ai_system_nonce`` 表登记首用 / 判定重放，成功请求同时写入真实
``sbp_ai_system_idempotency`` 行（两表行均在结束时清理）。本机数据库不可达时由 ``@requires_db`` 跳过。
"""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import delete

from app.core.database import async_session_factory
from app.core.router_class import _REDACTED
from app.core.security_signature import HEADER_SIGNATURE, SIGNATURE_HEADERS
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.system.idempotency.model import SystemIdempotencyModel
from app.modules.system.nonce.model import SystemNonceModel
from app.modules_api.base.idempotency import SCOPE_REQUEST
from tests.modules_api.cti.cti_support import (
    CLIENT_ID,
    CTI_SUMMARY,
    ENDPOINT,
    INVALID_PARAMETERS_MESSAGE,
    PROBLEM,
    assert_audit_omits,
    assert_contract_error,
    assert_security_check,
    catalog_items,
    capture_audits,
    configure_cti_settings,
    encode_body,
    expected_matches,
    load_catalog,
    payload,
    post,
    redacted_payload_body,
    signed_headers,
)
from tests.support import requires_db


@pytest.fixture(autouse=True)
def _cti_db_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离 CTI 目录快照与契约配置；不替换 nonce 台账（本文件验证真实防重放台账）。"""
    catalog_module.reset_cti_catalog_cache()
    configure_cti_settings(monkeypatch)
    yield
    catalog_module.reset_cti_catalog_cache()


async def _cleanup_nonces(client_id: str, nonces: list[str]) -> None:
    """删掉本用例写入台账的 nonce 行，避免测试数据残留。"""
    async with async_session_factory() as session:
        await session.execute(
            delete(SystemNonceModel).where(
                SystemNonceModel.client_id == client_id,
                SystemNonceModel.nonce.in_(nonces),
            )
        )
        await session.commit()


async def _cleanup_idempotency_rows(request_ids: list[str]) -> None:
    """删掉本用例写入幂等台账的行，避免测试数据残留。"""
    async with async_session_factory() as session:
        await session.execute(
            delete(SystemIdempotencyModel).where(
                SystemIdempotencyModel.scope == SCOPE_REQUEST,
                SystemIdempotencyModel.biz_id.in_(request_ids),
            )
        )
        await session.commit()


@requires_db
async def test_cti_real_nonce_ledger_first_use_replay_and_fresh_nonce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实台账：首用 200、同 nonce 重放 401 reused、换新 nonce 的 400 仍记首用。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    request_id = f"req-cti-{uuid.uuid4().hex[:12]}"
    nonce = f"cti-db-{uuid.uuid4().hex}"
    body = encode_body(payload(request_id=request_id))
    headers = signed_headers(body, nonce=nonce)
    digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]
    expected_body = {"request_id": request_id, "matches": expected_matches()}
    fresh_request_id = f"req-cti-{uuid.uuid4().hex[:12]}"
    fresh_nonce = f"cti-db-{uuid.uuid4().hex}"
    used_nonces: list[str] = [nonce, fresh_nonce]

    try:
        first = await post(body, headers=headers)
        assert first.status_code == 200
        assert first.json() == expected_body
        assert PROBLEM not in first.text
        assert stub.embed_query_calls == [PROBLEM]
        assert len(captured) == 1
        first_record = captured[0]
        assert first_record["username"] == f"client:{CLIENT_ID}"
        assert first_record["status"] == 0
        assert first_record["response_code"] == 200
        assert first_record["description"] == CTI_SUMMARY
        assert first_record["request_path"] == ENDPOINT
        assert first_record["request_method"] == "POST"
        assert first_record["request_query"] is None
        assert first_record["request_payload"] == {
            "body": redacted_payload_body(request_id=request_id)
        }
        assert first_record["response_json"] == expected_body
        assert first_record["auth_mode"] == "hmac"
        assert first_record["client_id"] == CLIENT_ID
        assert first_record["request_id"] == request_id
        first_check = assert_security_check(
            first_record,
            headers_present=list(SIGNATURE_HEADERS),
            nonce_state="first_use",
            signature_result="passed",
            failure_code=None,
        )
        assert first_check["signature_digest"] == digest
        assert_audit_omits(first_record, PROBLEM)

        replayed = await post(body, headers=headers)
        nonce_message = "nonce 已使用（疑似重放请求），请重新生成。"
        assert_contract_error(
            replayed,
            status_code=401,
            code="UNAUTHORIZED",
            message=nonce_message,
            retryable=False,
            request_id=request_id,
        )
        assert PROBLEM not in replayed.text
        assert len(captured) == 2
        second_record = captured[1]
        assert second_record["username"] == "anonymous"
        assert second_record["status"] == 1
        assert second_record["response_code"] == 401
        assert second_record["description"] == f"{CTI_SUMMARY} | {nonce_message}"
        assert second_record["response_json"] == {"error": nonce_message}
        assert second_record["auth_mode"] == "hmac"
        assert second_record["client_id"] == CLIENT_ID
        assert second_record["request_id"] == request_id
        assert second_record["request_payload"] == {
            "body": redacted_payload_body(request_id=request_id)
        }
        second_check = assert_security_check(
            second_record,
            headers_present=list(SIGNATURE_HEADERS),
            nonce_state="reused",
            signature_result="passed",
            failure_code="UNAUTHORIZED",
        )
        assert second_check["signature_digest"] == digest
        assert_audit_omits(second_record, PROBLEM)

        # 新 request_id + 新 nonce + 空白 problem：验签与 nonce 首用照常完成，业务校验拒收 400
        blank_body = encode_body(payload(request_id=fresh_request_id, problem="   "))
        blank_headers = signed_headers(blank_body, nonce=fresh_nonce)
        blank_digest = (
            blank_headers[HEADER_SIGNATURE][:8] + blank_headers[HEADER_SIGNATURE][-4:]
        )
        rejected = await post(blank_body, headers=blank_headers)
        assert_contract_error(
            rejected,
            status_code=400,
            code="INVALID_REQUEST",
            message=INVALID_PARAMETERS_MESSAGE,
            retryable=False,
            request_id=fresh_request_id,
        )
        assert stub.embed_query_calls == [PROBLEM]
        assert len(captured) == 3
        third_record = captured[2]
        assert third_record["username"] == f"client:{CLIENT_ID}"
        assert third_record["status"] == 1
        assert third_record["response_code"] == 400
        assert third_record["description"] == f"{CTI_SUMMARY} | {INVALID_PARAMETERS_MESSAGE}"
        assert third_record["response_json"] == {"error": INVALID_PARAMETERS_MESSAGE}
        assert third_record["request_payload"] == {
            "body": redacted_payload_body(request_id=fresh_request_id)
        }
        assert third_record["request_id"] == fresh_request_id
        third_check = assert_security_check(
            third_record,
            headers_present=list(SIGNATURE_HEADERS),
            nonce_state="first_use",
            signature_result="passed",
            failure_code="INVALID_REQUEST",
        )
        assert third_check["signature_digest"] == blank_digest
        assert _REDACTED not in rejected.text
    finally:
        await _cleanup_nonces(CLIENT_ID, used_nonces)
        await _cleanup_idempotency_rows([request_id, fresh_request_id])
