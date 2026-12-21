"""``POST /v1/tickets/cti/match`` 最高 seam HTTP 回归测试（不连库）。

自签五头走真实验签依赖链与真实审计组装（落库派发换成收集），内存 nonce / 幂等台账替身，
目录由接口 02 的 MockTransport 与确定性嵌入桩刷新。覆盖注册与路由数日志、400 校验矩阵、
401 验签矩阵与重放、503 映射矩阵、成功与空目录，以及审计脱敏与日志不落原文。
"""

import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import FastAPI

import app.modules as modules_pkg
import app.modules_api as modules_api_module
from app import create_app
from app.api.v1 import routers as admin_routers
from app.config.setting import settings
from app.core import router_class
from app.core.router_class import _REDACTED
from app.core.security_signature import (
    HEADER_CLIENT_ID,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_VERSION,
    SIGNATURE_HEADERS,
    now_ms,
)
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.cti.cti_match import service as service_module
from app.modules_api import register_api
from app.modules_api.base import deps as deps_module
from app.modules_api.base import signature as signature_module
from app.modules_api.base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CATALOG_UNAVAILABLE,
    INVALID_REQUEST,
    UNAUTHORIZED,
    ContractApiError,
)
from app.modules_api.cti.cti_match import controller as controller_module
from app.modules_api.cti.cti_match.controller import CtiContractApiRoute, CtiRouter
from app.modules_api.router import DEC_DOMAIN_CONTROLLERS, DOMAIN_CONTROLLERS
from tests.modules_api.cti.cti_support import (
    CATALOG_UNAVAILABLE_MESSAGE,
    CLIENT_ID,
    CTI_SUMMARY,
    ENDPOINT,
    INVALID_PARAMETERS_MESSAGE,
    PROBLEM,
    REQUEST_ID,
    MemoryNonceStore,
    RecordingLogger,
    assert_audit_omits,
    assert_catalog_unavailable,
    assert_contract_error,
    assert_security_check,
    catalog_items,
    capture_audits,
    configure_cti_settings,
    encode_body,
    expected_matches,
    install_idempotency_ledger,
    load_catalog,
    payload,
    post,
    redacted_payload_body,
    signed_headers,
)
from tests.support import call

#: 契约当前实测路由总数（/v1：kb 22 + 语音质检 3 + CTI 1；/v3：AI 预测 1）
_LIVE_ROUTE_COUNT = 27


@pytest.fixture(autouse=True)
def _cti_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离 CTI 目录快照、契约配置与内存 nonce / 幂等台账，并开启 DEBUG 审计采集。"""
    catalog_module.reset_cti_catalog_cache()
    configure_cti_settings(monkeypatch)
    monkeypatch.setattr(deps_module, "nonce_store", MemoryNonceStore())
    install_idempotency_ledger(monkeypatch)
    yield
    catalog_module.reset_cti_catalog_cache()


def test_cti_router_registered_and_route_count_log_uses_live_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """路由总表登记 cti、路由数日志按实测 27 条输出、缺密钥告警点名 cti 与 /v3 映射。"""
    assert DOMAIN_CONTROLLERS["cti"] == [CtiRouter]
    assert CtiRouter.route_class is CtiContractApiRoute
    assert [route.path for route in CtiRouter.routes] == ["/tickets/cti/match"]
    assert isinstance(CtiRouter.routes[0], CtiContractApiRoute)
    live_count = sum(
        len(controller.routes)
        for routers in (DOMAIN_CONTROLLERS, DEC_DOMAIN_CONTROLLERS)
        for controllers in routers.values()
        for controller in controllers
    )
    assert live_count == _LIVE_ROUTE_COUNT

    schema = create_app().openapi()
    operation = schema["paths"][ENDPOINT]["post"]
    assert operation["summary"] == CTI_SUMMARY
    assert {"200", "400", "401", "503"} <= set(operation["responses"])
    # 域登记只预留表前缀与 /v1 路由：不新增管理台页面与 /api/v1/cti/* 接口
    assert "cti" not in admin_routers.DOMAIN_CONTROLLERS
    assert not any(path.startswith("/api/v1/cti") for path in schema["paths"])
    assert "sbp_ai_cti_" in (modules_pkg.__doc__ or "")

    logs = RecordingLogger()
    monkeypatch.setattr(modules_api_module, "logger", logs)
    register_api(FastAPI())
    assert any(f"已挂载：{_LIVE_ROUTE_COUNT} 条路由" in line for line in logs.records)
    assert all("CONTRACT_V1_SHARED_SECRET 未配置" not in line for line in logs.records)

    logs.records.clear()
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", "")
    register_api(FastAPI())
    assert any("cti 为 CATALOG_UNAVAILABLE" in line for line in logs.records)
    assert any("/v3/dec 为 SERVICE_UNAVAILABLE" in line for line in logs.records)


async def test_cti_route_not_mounted_when_contract_v1_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """``CONTRACT_V1_ENABLE=false`` 时端点不挂载：OpenAPI 无此路径，POST 返回 404。"""
    monkeypatch.setattr(settings, "CONTRACT_V1_ENABLE", False)
    app = create_app()
    assert ENDPOINT not in app.openapi()["paths"]

    captured = capture_audits(monkeypatch)
    response = await post(encode_body(payload()))

    assert response.status_code == 404
    assert captured == []


async def test_cti_signature_failure_matrix_returns_401_and_audits_without_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验签各类失败：401 UNAUTHORIZED + WWW-Authenticate + 回显 request_id，审计不含 problem 原文。"""
    captured = capture_audits(monkeypatch)
    body = encode_body(payload())

    def _headers(**overrides: Any) -> dict[str, str]:
        """按默认参数自签五头；用例改 secret / client / timestamp / nonce 制造各类失败。"""
        return signed_headers(
            body,
            secret=overrides.get("secret"),
            client_id=overrides.get("client_id"),
            timestamp_ms=overrides.get("timestamp_ms"),
            nonce=overrides.get("nonce", f"sig-{uuid.uuid4().hex}"),
        )

    base = _headers()
    cases: list[tuple[dict[str, str], str, list[str], str | None, bool]] = []
    for missing_header in SIGNATURE_HEADERS:
        headers = {key: value for key, value in base.items() if key != missing_header}
        cases.append(
            (
                headers,
                f"缺少签名请求头：{missing_header}。",
                [name for name in SIGNATURE_HEADERS if name != missing_header],
                None if missing_header == HEADER_CLIENT_ID else CLIENT_ID,
                missing_header != HEADER_TIMESTAMP,
            )
        )
    cases.extend(
        [
            (
                {},
                f"缺少签名请求头：{'、'.join(SIGNATURE_HEADERS)}。",
                [],
                None,
                False,
            ),
            (
                {**base, HEADER_VERSION: "v2"},
                "不支持的签名版本：v2（当前仅 v1）。",
                list(SIGNATURE_HEADERS),
                CLIENT_ID,
                True,
            ),
            (
                _headers(client_id="other-client"),
                "客户端标识无效。",
                list(SIGNATURE_HEADERS),
                "other-client",
                True,
            ),
            (
                _headers(timestamp_ms=123),
                "时间戳须为 13 位 Unix 毫秒。",
                list(SIGNATURE_HEADERS),
                CLIENT_ID,
                False,
            ),
            (
                _headers(timestamp_ms=now_ms() - 360_000),
                "请求时间戳超出允许窗口，请校准时钟后重新签名。",
                list(SIGNATURE_HEADERS),
                CLIENT_ID,
                True,
            ),
            (
                _headers(nonce="short"),
                "nonce 须为 16–128 位字母、数字、下划线或连字符。",
                list(SIGNATURE_HEADERS),
                CLIENT_ID,
                True,
            ),
            (
                _headers(secret="wrong-secret"),
                "服务签名认证失败，请检查签名、时间戳和 nonce。",
                list(SIGNATURE_HEADERS),
                CLIENT_ID,
                True,
            ),
        ]
    )

    for headers, message, present, client_id, deviation_is_int in cases:
        before = len(captured)
        response = await call("POST", ENDPOINT, body=body, headers=headers)
        assert_contract_error(
            response,
            status_code=401,
            code=UNAUTHORIZED,
            message=message,
            retryable=False,
            request_id=REQUEST_ID,
        )
        assert PROBLEM not in response.text
        assert len(captured) == before + 1
        record = captured[-1]
        assert record["status"] == 1
        assert record["response_code"] == 401
        assert record["description"] == f"{CTI_SUMMARY} | {message}"
        assert record["response_json"] == {"error": message}
        assert record["request_path"] == ENDPOINT
        assert record["request_method"] == "POST"
        assert record["auth_mode"] == "hmac"
        assert record["client_id"] == client_id
        assert record["request_id"] == REQUEST_ID
        assert record["request_payload"] == {"body": redacted_payload_body()}
        assert_security_check(
            record,
            headers_present=present,
            nonce_state="not_checked",
            signature_result="failed",
            failure_code=UNAUTHORIZED,
            deviation_is_int=deviation_is_int,
        )
        assert_audit_omits(record, PROBLEM)


async def test_cti_nonce_replay_returns_401_and_marks_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    """同 nonce 二次到达：401 拒收并回显 request_id，审计保留 passed/reused 且不含 problem 原文。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    body = encode_body(payload())
    nonce = f"replay-{uuid.uuid4().hex}"
    headers = signed_headers(body, nonce=nonce)
    digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]
    expected_body = {"request_id": REQUEST_ID, "matches": expected_matches()}

    first = await post(body, headers=headers)
    assert first.status_code == 200
    assert first.json() == expected_body
    assert PROBLEM not in first.text
    assert len(captured) == 1
    first_record = captured[0]
    assert first_record["status"] == 0
    assert first_record["response_code"] == 200
    assert first_record["description"] == CTI_SUMMARY
    assert first_record["response_json"] == expected_body
    assert first_record["request_payload"] == {"body": redacted_payload_body()}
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
        code=UNAUTHORIZED,
        message=nonce_message,
        retryable=False,
        request_id=REQUEST_ID,
    )
    assert PROBLEM not in replayed.text
    assert stub.embed_query_calls == [PROBLEM]
    assert len(captured) == 2
    second_record = captured[1]
    assert second_record["status"] == 1
    assert second_record["response_code"] == 401
    assert second_record["description"] == f"{CTI_SUMMARY} | {nonce_message}"
    assert second_record["response_json"] == {"error": nonce_message}
    assert second_record["auth_mode"] == "hmac"
    assert second_record["client_id"] == CLIENT_ID
    assert second_record["request_id"] == REQUEST_ID
    assert second_record["request_payload"] == {"body": redacted_payload_body()}
    second_check = assert_security_check(
        second_record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="reused",
        signature_result="passed",
        failure_code=UNAUTHORIZED,
    )
    assert second_check["signature_digest"] == digest
    assert_audit_omits(second_record, PROBLEM)


async def test_cti_non_json_body_returns_400_and_audit_redacts_raw_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 JSON 正文：400 INVALID_REQUEST 且不回显 request_id，审计原文整段落掩码。"""
    captured = capture_audits(monkeypatch)
    raw_body = "not-json-机密问题原文".encode()

    response = await call("POST", ENDPOINT, body=raw_body)

    assert response.headers.get("www-authenticate") is None
    data = response.json()
    assert set(data) == {"error"}
    error = data["error"]
    assert error["code"] == INVALID_REQUEST
    assert error["retryable"] is False
    assert error["message"].endswith("无效：JSON decode error")
    assert "not-json-机密问题原文" not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{CTI_SUMMARY} | {error['message']}"
    assert record["response_json"] == {"error": error["message"]}
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_payload"] == {"body": _REDACTED}
    assert record["auth_mode"] is None
    assert record["client_id"] is None
    assert record["request_id"] is None
    assert record["security_check"] is None
    assert_audit_omits(record, "not-json-机密问题原文")


@pytest.mark.parametrize(
    ("json_body", "secret"),
    [
        (b"null", None),
        ('"机密问题原文"'.encode(), "机密问题原文"),
        (b"123", None),
    ],
)
async def test_cti_non_object_json_bodies_return_400_and_audit_without_problem(
    monkeypatch: pytest.MonkeyPatch, json_body: bytes, secret: str | None
) -> None:
    """JSON 标量正文：400 INVALID_REQUEST、不回显 request_id，审计 body 整段落掩码。"""
    captured = capture_audits(monkeypatch)
    message = "Input should be a valid dictionary or object to extract fields from"

    response = await post(json_body)

    assert_contract_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        message=message,
        retryable=False,
        request_id=None,
    )
    assert "机密问题原文" not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{CTI_SUMMARY} | {message}"
    assert record["response_json"] == {"error": message}
    assert record["request_payload"] == {"body": _REDACTED}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] is None
    assert record["username"] == f"client:{CLIENT_ID}"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    if secret is not None:
        assert_audit_omits(record, secret)


async def test_cti_array_json_body_returns_400_and_audits_redacted_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """JSON 数组正文：400 INVALID_REQUEST，审计逐项脱敏 problem 且不回显 request_id。"""
    captured = capture_audits(monkeypatch)
    body = encode_body([payload()])
    message = "Input should be a valid dictionary or object to extract fields from"

    response = await post(body)

    assert_contract_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        message=message,
        retryable=False,
        request_id=None,
    )
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{CTI_SUMMARY} | {message}"
    assert record["response_json"] == {"error": message}
    assert record["request_payload"] == {"body": [redacted_payload_body()]}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] is None
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    assert_audit_omits(record, PROBLEM)


@pytest.mark.parametrize(
    (
        "request_payload",
        "expected_request_id",
        "expected_message",
        "expected_audit_body",
        "expected_username",
    ),
    [
        (
            {**payload(), "user_id": "u-1"},
            REQUEST_ID,
            "user_id 无效：Extra inputs are not permitted",
            {"request_id": REQUEST_ID, "problem": _REDACTED, "user_id": "u-1"},
            "user:u-1",
        ),
        (
            payload(problem=123),
            REQUEST_ID,
            "problem 无效：Input should be a valid string",
            {"request_id": REQUEST_ID, "problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
        (
            payload(request_id=123),
            None,
            "request_id 无效：Input should be a valid string",
            {"request_id": 123, "problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
        (
            {"request_id": REQUEST_ID},
            REQUEST_ID,
            "problem 无效：Field required",
            {"request_id": REQUEST_ID},
            f"client:{CLIENT_ID}",
        ),
        (
            {"problem": PROBLEM},
            None,
            "request_id 无效：Field required",
            {"problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
        (
            payload(request_id=""),
            None,
            f"request_id 无效：Value error, {INVALID_PARAMETERS_MESSAGE}",
            {"request_id": "", "problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
        (
            payload(request_id="   "),
            "   ",
            f"request_id 无效：Value error, {INVALID_PARAMETERS_MESSAGE}",
            {"request_id": "   ", "problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
        (
            payload(request_id="r" * 129),
            "r" * 129,
            f"request_id 无效：Value error, {INVALID_PARAMETERS_MESSAGE}",
            {"request_id": "r" * 129, "problem": _REDACTED},
            f"client:{CLIENT_ID}",
        ),
    ],
)
async def test_cti_pydantic_validation_failures_return_400_without_problem_in_audit(
    monkeypatch: pytest.MonkeyPatch,
    request_payload: dict[str, Any],
    expected_request_id: str | None,
    expected_message: str,
    expected_audit_body: dict[str, Any],
    expected_username: str,
) -> None:
    """字段校验失败矩阵：400 错误体 + 回显规则，审计描述与错误体一致且不含 problem 原文。"""
    captured = capture_audits(monkeypatch)
    body = encode_body(request_payload)

    response = await post(body)

    assert_contract_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        message=expected_message,
        retryable=False,
        request_id=expected_request_id,
    )
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{CTI_SUMMARY} | {expected_message}"
    assert record["response_json"] == {"error": expected_message}
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_payload"] == {"body": expected_audit_body}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["username"] == expected_username
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    assert_audit_omits(record, PROBLEM)


async def test_cti_problem_blank_or_over_2000_returns_400_without_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """problem 去空白后为空或超 2000 码点：400 统一文案，不截断、不调用嵌入、审计脱敏。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    over_limit_problem = "机密问题原文" + "长" * 1995
    assert len(over_limit_problem) == 2001
    invalid_problems = ["   \t\n ", over_limit_problem, f"  {over_limit_problem}  "]

    for problem in invalid_problems:
        body = encode_body(payload(problem=problem))
        response = await post(body)
        assert_contract_error(
            response,
            status_code=400,
            code=INVALID_REQUEST,
            message=INVALID_PARAMETERS_MESSAGE,
            retryable=False,
            request_id=REQUEST_ID,
        )
        assert "机密问题原文" not in response.text
        record = captured[-1]
        assert record["status"] == 1
        assert record["response_code"] == 400
        assert record["description"] == f"{CTI_SUMMARY} | {INVALID_PARAMETERS_MESSAGE}"
        assert record["response_json"] == {"error": INVALID_PARAMETERS_MESSAGE}
        assert record["request_payload"] == {"body": redacted_payload_body()}
        assert record["auth_mode"] == "hmac"
        assert record["client_id"] == CLIENT_ID
        assert record["request_id"] == REQUEST_ID
        assert_security_check(
            record,
            headers_present=list(SIGNATURE_HEADERS),
            nonce_state="first_use",
            signature_result="passed",
            failure_code=INVALID_REQUEST,
        )
        assert_audit_omits(record, "机密问题原文", "长" * 20)

    assert len(captured) == len(invalid_problems)
    assert stub.embed_query_calls == []


async def test_cti_problem_boundary_2000_code_points_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """problem 去空白后恰好 2000 码点：整段送嵌入、不截断，返回契约匹配结果。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    boundary_problem = "VPN " + "问" * 1996
    assert len(boundary_problem) == 2000

    response = await post(encode_body(payload(problem=f"  {boundary_problem}  ")))

    expected_body = {"request_id": REQUEST_ID, "matches": expected_matches()}
    assert response.status_code == 200
    assert response.json() == expected_body
    assert stub.embed_query_calls == [boundary_problem]
    assert boundary_problem not in response.text
    assert "问" not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 0
    assert record["response_code"] == 200
    assert record["description"] == CTI_SUMMARY
    assert record["response_json"] == expected_body
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_audit_omits(record, boundary_problem, "问" * 50)


async def test_cti_success_returns_contract_result_and_audits_redacted_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功路径：确定性嵌入返回契约结果，审计 problem 落 ``******`` 且不含原文。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    captured = capture_audits(monkeypatch)
    body = encode_body(payload())
    headers = signed_headers(body)
    digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]

    response = await post(body, headers=headers)

    expected_body = {"request_id": REQUEST_ID, "matches": expected_matches()}
    assert response.status_code == 200
    assert response.json() == expected_body
    assert stub.embed_query_calls == [PROBLEM]
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["username"] == f"client:{CLIENT_ID}"
    assert record["status"] == 0
    assert record["response_code"] == 200
    assert record["description"] == CTI_SUMMARY
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_query"] is None
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert record["response_json"] == expected_body
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    check = assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=None,
    )
    assert check["signature_digest"] == digest
    assert "problem" not in router_class._SENSITIVE_KEYS
    assert_audit_omits(record, PROBLEM)


async def test_cti_valid_empty_catalog_returns_200_with_empty_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有效空目录：200 与空 matches，不调用嵌入，审计仍脱敏 problem。"""
    _, stub = await load_catalog(monkeypatch, [])
    assert stub.embed_texts_calls == []

    def fail_if_called() -> Any:
        raise AssertionError("有效空目录不应调用嵌入")

    monkeypatch.setattr(service_module, "get_embedding_client", fail_if_called)
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    expected_body = {"request_id": REQUEST_ID, "matches": []}
    assert response.status_code == 200
    assert response.json() == expected_body
    assert stub.embed_query_calls == []
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 0
    assert record["response_code"] == 200
    assert record["description"] == CTI_SUMMARY
    assert record["response_json"] == expected_body
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_audit_omits(record, PROBLEM)


async def test_cti_missing_shared_secret_returns_503_catalog_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺入站共享密钥：失败关闭为 503 CATALOG_UNAVAILABLE（retryable=true），审计不含原文。"""
    captured = capture_audits(monkeypatch)
    body = encode_body(payload())
    headers = signed_headers(body)
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", "")

    response = await post(body, headers=headers)

    assert_catalog_unavailable(response)
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="not_checked",
        signature_result="skipped",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM)


async def test_cti_nonce_store_failure_maps_to_503_catalog_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """nonce 台账不可用：映射 503 CATALOG_UNAVAILABLE，不暴露内部台账文案与 problem。"""

    class _BrokenNonceStore:
        """台账异常桩：模拟数据库不可用时的 ContractApiError。"""

        async def register(self, **_kwargs: Any) -> bool:
            raise ContractApiError(
                AUTHORIZATION_UNAVAILABLE, "签名防重放台账暂不可用，请稍后重试。"
            )

    monkeypatch.setattr(deps_module, "nonce_store", _BrokenNonceStore())
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    assert_catalog_unavailable(response)
    assert "签名防重放台账" not in response.text
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="not_checked",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM, "签名防重放台账")


async def test_cti_without_usable_snapshot_returns_503_catalog_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无可用目录副本：503 CATALOG_UNAVAILABLE、触发后台强刷，不出现 INTERNAL_ERROR 等码。"""
    scheduled: list[bool] = []
    monkeypatch.setattr(
        catalog_module,
        "schedule_refresh",
        lambda *, force=False: scheduled.append(force),
    )
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    assert_catalog_unavailable(response)
    assert scheduled == [True]
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM)


async def test_cti_stale_snapshot_over_30_minutes_returns_503_catalog_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧副本墙钟超过 30 分钟：按不可用返回 503，不调用嵌入并触发后台强刷。"""
    snapshot, stub = await load_catalog(monkeypatch, catalog_items())
    stale = replace(
        snapshot,
        fetched_at=datetime.now(timezone.utc) - timedelta(seconds=1801),
        fetched_mono=time.monotonic(),
    )
    monkeypatch.setattr(catalog_module, "_snapshot", stale)
    stub.embed_query_calls.clear()
    scheduled: list[bool] = []
    monkeypatch.setattr(
        catalog_module,
        "schedule_refresh",
        lambda *, force=False: scheduled.append(force),
    )
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    assert_catalog_unavailable(response)
    assert stub.embed_query_calls == []
    assert scheduled == [True]
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM)


async def test_cti_embedding_failure_returns_503_without_leaking_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询向量化异常：映射 503 CATALOG_UNAVAILABLE，响应 / 审计 / 日志均不泄漏异常与问题原文。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    stub.query_error = RuntimeError(f"嵌入异常-{PROBLEM}")
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    assert_catalog_unavailable(response)
    assert "嵌入异常" not in response.text
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM, "嵌入异常")


async def test_cti_timeout_returns_503_catalog_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """匹配整体超时：在预算内返回 503 CATALOG_UNAVAILABLE，审计不含 problem 原文。"""
    _, stub = await load_catalog(monkeypatch, catalog_items())
    stub.query_delay = 5.0
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 0.05)
    captured = capture_audits(monkeypatch)

    started = time.monotonic()
    response = await post(encode_body(payload()))
    elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert_catalog_unavailable(response)
    assert stub.embed_query_calls == [PROBLEM]
    assert PROBLEM not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM)


async def test_cti_unexpected_exception_maps_to_503_and_logs_without_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """控制器未预期异常：兜底 503 CATALOG_UNAVAILABLE；日志只含请求编号与异常类型。"""
    logs = RecordingLogger()

    async def boom(*, request_id: str, problem: str) -> Any:
        raise RuntimeError(f"异常原文-{problem}")

    monkeypatch.setattr(controller_module, "match_cti_problem", boom)
    monkeypatch.setattr(controller_module, "logger", logs)
    captured = capture_audits(monkeypatch)

    response = await post(encode_body(payload()))

    assert_catalog_unavailable(response)
    assert "异常原文" not in response.text
    assert PROBLEM not in response.text
    assert logs.records
    assert any(
        f"request_id={REQUEST_ID}" in line and "error_type=RuntimeError" in line
        for line in logs.records
    )
    assert all(PROBLEM not in line and "异常原文" not in line for line in logs.records)
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{CTI_SUMMARY} | {CATALOG_UNAVAILABLE_MESSAGE}"
    assert record["response_json"] == {"error": CATALOG_UNAVAILABLE_MESSAGE}
    assert record["request_payload"] == {"body": redacted_payload_body()}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CATALOG_UNAVAILABLE,
    )
    assert_audit_omits(record, PROBLEM, "异常原文")


async def test_cti_signature_failure_debug_log_does_not_print_request_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DEBUG 下验签失败：只打印长度与摘要，关闭请求体原文打印（日志不含 problem）。"""
    logs = RecordingLogger()
    monkeypatch.setattr(signature_module, "logger", logs)
    body = encode_body(payload())
    headers = signed_headers(body, secret="wrong-secret")

    response = await post(body, headers=headers)

    assert_contract_error(
        response,
        status_code=401,
        code=UNAUTHORIZED,
        message="服务签名认证失败，请检查签名、时间戳和 nonce。",
        retryable=False,
        request_id=REQUEST_ID,
    )
    assert len(logs.records) == 1
    assert "验签失败 UNAUTHORIZED" in logs.records[0]
    assert "body_sha256=" in logs.records[0]
    assert all("请求体原文" not in line for line in logs.records)
    assert all(PROBLEM not in line for line in logs.records)


async def test_other_contract_routes_keep_problem_verbatim_in_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """其它既有 /v1 路由的审计仍原样保留 problem（请求级脱敏只作用于 CTI）。"""
    captured = capture_audits(monkeypatch)
    other_path = "/v1/knowledge/search"
    body = encode_body({"request_id": "req-other", "problem": PROBLEM})

    response = await call("POST", other_path, body=body)

    assert response.status_code == 401
    assert response.json()["request_id"] == "req-other"
    assert "problem" not in router_class._SENSITIVE_KEYS
    assert len(captured) == 1
    record = captured[0]
    assert record["request_path"] == other_path
    assert record["response_code"] == 401
    assert record["request_id"] == "req-other"
    assert record["request_payload"] == {
        "body": {"request_id": "req-other", "problem": PROBLEM}
    }
