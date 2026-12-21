"""`POST /v3/dec/chat` 出站编排矩阵：并行、超时、重试 / 不重试、总预算、业务码分流与缓存。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.modules.predict.dec import facts as facts_module
from app.modules_api.base.errors import (
    CONFIG_NOT_FOUND,
    DEFAULT_MESSAGES,
    FACTS_EXPIRED,
    SERVICE_UNAVAILABLE,
    VERSION_MISMATCH,
)
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    OTHER_CONFIG_VERSION,
    config_envelope,
    expected_open_first_body,
    facts_data,
    facts_envelope,
)
from tests.modules_api.predict.dec_support import (
    GSI_BASE_URL,
    GSI_CLIENT_ID,
    REQUEST_ID,
    SUMMARY,
    DecEndpointEnv,
    assert_dec_error,
    capture_audits,
    config_calls,
    dec_environment,
    delayed,
    facts_calls,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
)


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个出站用例独占空配置缓存、内存 nonce / 幂等台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


@pytest.fixture
def sleep_calls(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """替换退避等待为记录器：跳过真实等待并断言退避序列。"""
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)

    monkeypatch.setattr(facts_module, "_sleep", fake_sleep)
    return calls


def _assert_signed_outbound_headers(item: dict[str, Any]) -> None:
    """断言出站请求带五头签名与 JSON 内容类型。"""
    headers = item["headers"]
    assert headers["x-ai-signature-version"] == "v1"
    assert headers["x-ai-client-id"] == GSI_CLIENT_ID
    signature = headers["x-ai-signature"]
    assert len(signature) == 64
    assert signature == signature.lower()
    assert all(char in "0123456789abcdef" for char in signature)
    assert len(headers["x-ai-timestamp"]) == 13
    assert len(headers["x-ai-nonce"]) >= 16
    assert headers["content-type"].startswith("application/json")


async def test_config_and_facts_are_fetched_in_parallel(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
) -> None:
    """03 与 04 并发回查：两路同时到达才放行，串行实现会因互相等待而超时。"""
    both_started = asyncio.Event()
    started: set[str] = set()

    async def wait_for_peer(kind: str, body: dict[str, Any]) -> dict[str, Any]:
        started.add(kind)
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=0.5)
        return body

    async def config_spec(_request: httpx.Request) -> dict[str, Any]:
        return await wait_for_peer("config", config_envelope())

    async def facts_spec(_request: httpx.Request) -> dict[str, Any]:
        return await wait_for_peer("facts", facts_envelope())

    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_spec, facts=facts_spec),
    )

    response = await post_dec()

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    assert len(config_calls(calls)) == 1
    assert len(facts_calls(calls)) == 1
    assert sleep_calls == []


async def test_single_attempt_timeout_returns_503(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
) -> None:
    """单次出站超时：按 DEC_HTTP_TIMEOUT_SECONDS 截断并返回 503，不无限等待。"""
    monkeypatch.setattr(settings, "DEC_HTTP_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    monkeypatch.setattr(settings, "DEC_HTTP_RETRY_BACKOFF_SECONDS", 0.0)
    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=delayed(1.0, facts_envelope())),
    )

    started = time.perf_counter()
    response = await post_dec()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.8
    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert len(facts_calls(calls)) == 1
    assert len(config_calls(calls)) == 1
    assert sleep_calls == []
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["security_check"]["failure_code"] == SERVICE_UNAVAILABLE


async def test_transient_failures_retry_with_exponential_backoff(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
) -> None:
    """5xx 属暂时性失败：最多再试 2 次、退避 0.2 → 0.4，每次出站都重新签名。"""
    monkeypatch.setattr(settings, "DEC_HTTP_RETRY_BACKOFF_SECONDS", 0.2)
    config_attempts = 0

    async def flaky_config(_request: httpx.Request) -> httpx.Response:
        nonlocal config_attempts
        config_attempts += 1
        if config_attempts < 3:
            return httpx.Response(500, json={"code": 500, "msg": "err"})
        return httpx.Response(200, json=config_envelope())

    capture_audits(monkeypatch)
    calls = install_dec_transport(monkeypatch, make_dec_handler(config=flaky_config))

    response = await post_dec()

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    assert sleep_calls == [0.2, 0.4]
    assert len(config_calls(calls)) == 3
    assert len(facts_calls(calls)) == 1
    for item in calls:
        _assert_signed_outbound_headers(item)


_NON_RETRY_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("config-http-400", {"config": httpx.Response(400, json={"code": 400})}, "config"),
    ("config-business-400", {"config": config_envelope(code=400)}, "config"),
    (
        "config-invalid-json",
        {
            "config": httpx.Response(
                200,
                text="not-json",
                headers={"Content-Type": "text/plain"},
            )
        },
        "config",
    ),
    ("facts-http-400", {"facts": httpx.Response(400, json={"code": 400})}, "facts"),
    ("facts-business-404", {"facts": facts_envelope(code=404)}, "facts"),
    (
        "facts-invalid-json",
        {
            "facts": httpx.Response(
                200,
                text="not-json",
                headers={"Content-Type": "text/plain"},
            )
        },
        "facts",
    ),
]


@pytest.mark.parametrize(
    ("case_label", "handler_kwargs", "kind"),
    _NON_RETRY_CASES,
    ids=[case[0] for case in _NON_RETRY_CASES],
)
async def test_non_retryable_failures_return_503_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
    case_label: str,
    handler_kwargs: dict[str, Any],
    kind: str,
) -> None:
    """4xx 与响应结构非法不重试：只出站一次、无退避，最终映射 503。"""
    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(monkeypatch, make_dec_handler(**handler_kwargs))

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert sleep_calls == []
    if kind == "config":
        assert len(config_calls(calls)) == 1
    else:
        assert len(facts_calls(calls)) == 1
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}
    record = captured[0]
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["security_check"]["failure_code"] == SERVICE_UNAVAILABLE


async def test_missing_outbound_secret_returns_503_without_http_calls(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
) -> None:
    """出站共享密钥缺失：建客户端前即失败，不产生任何 HTTP 调用且不重试。"""
    captured = capture_audits(monkeypatch)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", "")
    calls = install_dec_transport(monkeypatch)

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert calls == []
    assert sleep_calls == []
    assert len(dec_env.ledger.release_calls) == 1
    record = captured[0]
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["security_check"]["failure_code"] == SERVICE_UNAVAILABLE


@pytest.mark.parametrize("mode", ["business", "http"], ids=["business-429", "http-429"])
async def test_429_responses_retry_within_budget(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
    mode: str,
) -> None:
    """业务码 429 与 HTTP 429 均属暂时性失败：重试两次后成功。"""
    attempts = 0

    async def flaky_facts(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            if mode == "business":
                return httpx.Response(200, json=facts_envelope(code=429, msg="rate"))
            return httpx.Response(429, json={"code": 429, "msg": "rate"})
        return httpx.Response(200, json=facts_envelope())

    capture_audits(monkeypatch)
    calls = install_dec_transport(monkeypatch, make_dec_handler(facts=flaky_facts))

    response = await post_dec()

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    assert sleep_calls == [0.2, 0.4]
    assert len(facts_calls(calls)) == 3
    assert len(config_calls(calls)) == 1


async def test_total_budget_exhaustion_returns_503(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    sleep_calls: list[float],
) -> None:
    """两路都慢于总预算：预算耗尽统一 503，释放预约并记录失败审计。"""
    monkeypatch.setattr(settings, "DEC_TOTAL_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(
            config=delayed(1.5, config_envelope()),
            facts=delayed(1.5, facts_envelope()),
        ),
    )

    started = time.perf_counter()
    response = await post_dec()
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0
    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert len(facts_calls(calls)) == 1
    assert len(config_calls(calls)) == 1
    assert sleep_calls == []
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}
    assert record["security_check"]["failure_code"] == SERVICE_UNAVAILABLE


_BUSINESS_CODE_CASES: list[tuple[str, dict[str, Any], int, str]] = [
    ("config-business-404", {"config": config_envelope(code=404)}, 404, CONFIG_NOT_FOUND),
    (
        "config-http-404",
        {"config": httpx.Response(404, json={"code": 404, "msg": "missing"})},
        404,
        CONFIG_NOT_FOUND,
    ),
    ("facts-business-410", {"facts": facts_envelope(code=410)}, 410, FACTS_EXPIRED),
    ("config-business-500", {"config": config_envelope(code=500)}, 503, SERVICE_UNAVAILABLE),
    ("facts-business-404", {"facts": facts_envelope(code=404)}, 503, SERVICE_UNAVAILABLE),
]


@pytest.mark.parametrize(
    ("case_label", "handler_kwargs", "expected_status", "expected_code"),
    _BUSINESS_CODE_CASES,
    ids=[case[0] for case in _BUSINESS_CODE_CASES],
)
async def test_business_code_routing_matrix(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case_label: str,
    handler_kwargs: dict[str, Any],
    expected_status: int,
    expected_code: str,
) -> None:
    """业务码分流：03 的 404 → 404，04 的 410 → 410，其余失败统一 503。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    captured = capture_audits(monkeypatch)
    install_dec_transport(monkeypatch, make_dec_handler(**handler_kwargs))

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=expected_status,
        code=expected_code,
        request_id=REQUEST_ID,
    )
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == expected_status
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[expected_code]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[expected_code]}
    assert record["security_check"]["failure_code"] == expected_code
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


async def test_config_not_found_wins_over_slow_facts_expired(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """错误优先级 404 > 410：03 业务 404 立即胜出并取消在途的 04 回查。"""
    captured = capture_audits(monkeypatch)
    facts_finished = {"done": False}

    async def slow_facts(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1.5)
        facts_finished["done"] = True
        return httpx.Response(200, json=facts_envelope(code=410, msg="过期"))

    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(
            config=config_envelope(code=404, msg="配置不存在"),
            facts=slow_facts,
        ),
    )

    started = time.perf_counter()
    response = await post_dec()
    elapsed = time.perf_counter() - started

    assert_dec_error(
        response,
        status_code=404,
        code=CONFIG_NOT_FOUND,
        request_id=REQUEST_ID,
    )
    assert facts_finished["done"] is False
    assert elapsed < 1.0
    assert len(config_calls(calls)) == 1
    assert len(facts_calls(calls)) == 1
    assert captured[0]["security_check"]["failure_code"] == CONFIG_NOT_FOUND
    assert len(dec_env.ledger.release_calls) == 1


async def test_facts_expired_wins_over_config_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """错误优先级 410 > 503：04 业务 410 时即使 03 失败也返回 410。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    captured = capture_audits(monkeypatch)
    install_dec_transport(
        monkeypatch,
        make_dec_handler(
            config=httpx.Response(500, json={"code": 500, "msg": "err"}),
            facts=facts_envelope(code=410, msg="过期"),
        ),
    )

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=410,
        code=FACTS_EXPIRED,
        request_id=REQUEST_ID,
    )
    assert captured[0]["security_check"]["failure_code"] == FACTS_EXPIRED
    assert len(dec_env.ledger.release_calls) == 1


async def test_both_dependencies_failing_returns_503(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """两路都是普通依赖失败且无业务码优先级时，统一 503 SERVICE_UNAVAILABLE。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    captured = capture_audits(monkeypatch)
    install_dec_transport(
        monkeypatch,
        make_dec_handler(
            config=httpx.Response(500, json={"code": 500, "msg": "err"}),
            facts=httpx.Response(500, json={"code": 500, "msg": "err"}),
        ),
    )

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert captured[0]["security_check"]["failure_code"] == SERVICE_UNAVAILABLE
    assert len(dec_env.ledger.release_calls) == 1


async def test_invalid_config_structure_is_not_cached_and_success_is_cached(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """03 结构非法不写缓存：修复后重试会重新出站；成功后同版本缓存命中不再出站。"""
    state = {"valid": False}

    async def config_spec(_request: httpx.Request) -> dict[str, Any]:
        if not state["valid"]:
            return config_envelope({"timezone": "Asia/Shanghai", "journeys": "bad"})
        return config_envelope()

    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(monkeypatch, make_dec_handler(config=config_spec))

    first = await post_dec()

    assert_dec_error(
        first,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert len(config_calls(calls)) == 1
    facts_before = len(facts_calls(calls))

    state["valid"] = True
    retry = await post_dec()
    assert retry.status_code == 200
    assert retry.json() == expected_open_first_body(REQUEST_ID)
    assert len(config_calls(calls)) == 2

    other = await post_dec(home_payload(request_id="req-home-2"))
    assert other.status_code == 200
    assert other.json() == expected_open_first_body("req-home-2")
    assert len(config_calls(calls)) == 2
    assert len(facts_calls(calls)) == facts_before + 2
    assert len(captured) == 3
    assert captured[0]["status"] == 1
    assert captured[1]["status"] == 0
    assert captured[2]["status"] == 0


async def test_config_cache_hit_and_facts_fetched_per_request(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """03 缓存命中只出站一次；04 每次请求实拉，且两次请求的头与审计各自完整。"""
    captured = capture_audits(monkeypatch)
    first_payload = home_payload()
    second_payload = home_payload(request_id="req-home-2")

    first = await post_dec(first_payload)
    second = await post_dec(second_payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == expected_open_first_body(REQUEST_ID)
    assert second.json() == expected_open_first_body("req-home-2")
    config_records = config_calls(dec_env.calls)
    facts_records = facts_calls(dec_env.calls)
    assert len(config_records) == 1
    assert len(facts_records) == 2
    config_record = config_records[0]
    assert config_record["method"] == "GET"
    assert config_record["path"] == f"/gsi-api/internal/ai/dec-configs/v3/{CONFIG_VERSION}"
    assert config_record["url"] == f"{GSI_BASE_URL}/internal/ai/dec-configs/v3/{CONFIG_VERSION}"
    facts_record = facts_records[0]
    assert facts_record["method"] == "GET"
    assert facts_record["path"] == f"/gsi-api/internal/ai/dec-facts/v3/{FACTS_REF_OPEN_FIRST}"
    assert facts_record["url"] == f"{GSI_BASE_URL}/internal/ai/dec-facts/v3/{FACTS_REF_OPEN_FIRST}"
    _assert_signed_outbound_headers(config_record)
    _assert_signed_outbound_headers(facts_record)
    assert len(captured) == 2
    assert captured[0]["response_json"] == expected_open_first_body(REQUEST_ID)
    assert captured[1]["response_json"] == expected_open_first_body("req-home-2")
    assert len(dec_env.ledger.complete_calls) == 2


async def test_concurrent_same_version_requests_share_single_config_fetch(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """并发同版本请求只发起一次 03 出站（单飞），各自仍实拉 04 并成功返回。"""
    capture_audits(monkeypatch)

    async def slow_config(_request: httpx.Request) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return config_envelope()

    calls = install_dec_transport(monkeypatch, make_dec_handler(config=slow_config))
    first_payload = home_payload()
    second_payload = home_payload(request_id="req-home-2")

    first, second = await asyncio.gather(
        post_dec(first_payload),
        post_dec(second_payload),
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == expected_open_first_body(REQUEST_ID)
    assert second.json() == expected_open_first_body("req-home-2")
    assert len(config_calls(calls)) == 1
    assert len(facts_calls(calls)) == 2


async def test_facts_version_mismatch_returns_409(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """04 事实配置版本与请求不一致 → 409 VERSION_MISMATCH，不重试不写回执。"""
    captured = capture_audits(monkeypatch)
    install_dec_transport(
        monkeypatch,
        make_dec_handler(
            facts=facts_envelope(facts_data(config_version=OTHER_CONFIG_VERSION)),
        ),
    )

    response = await post_dec()

    assert_dec_error(
        response,
        status_code=409,
        code=VERSION_MISMATCH,
        request_id=REQUEST_ID,
    )
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 409
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[VERSION_MISMATCH]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[VERSION_MISMATCH]}
    assert record["security_check"]["failure_code"] == VERSION_MISMATCH
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}
