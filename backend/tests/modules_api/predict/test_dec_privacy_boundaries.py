"""预测 `/v3` 隐私边界回归：审计 / 运行日志 / 幂等回执的脱敏与强制留存口径。

只读视图的字段边界（不含员工档案、设备明细、progress 与请求标识）由
``test_dec_answer_endpoint.py`` 覆盖；本文件补齐其余三条通道：

1. 审计：请求体 ``message`` 字段落掩码，失败请求也不打印原文；事实明细不入审计；
2. 运行日志：观测行与链路日志不含 ``message`` 原文、卡片文本与员工事实明细；
3. 幂等回执：只存响应体与事件身份，不含请求正文与事实原文；
4. ``/v3`` 即使不在方法白名单内也强制留痕。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from loguru import logger as loguru_logger

from app.config.setting import settings
from app.core.router_class import _REDACTED
from app.core.security_signature import SIGNATURE_HEADERS
from app.modules.predict.dec.observability import DEC_OBSERVE_TAG
from app.modules_api.base.idempotency import SCOPE_REQUEST
from tests.modules.predict.dec_support import (
    FACTS_REF_OPEN_FIRST,
    expected_chat_selected_body,
)
from tests.modules_api.predict.dec_support import (
    CHAT_MESSAGE,
    CHAT_REQUEST_ID,
    ENDPOINT,
    REQUEST_ID,
    DecEndpointEnv,
    assert_audit_omits,
    capture_audits,
    chat_payload,
    dec_environment,
    encode_body,
    home_payload,
    post_dec,
    signed_headers,
)

#: 04 事实里的员工档案明细与卡片文本（任何运行日志 / 回执 / 审计都不应出现档案明细）
_EMPLOYEE_VALUES: tuple[str, ...] = (
    "销售部",
    "华东区",
    "Sales",
    "上海",
    "2026-12-13T09:00:00+08:00",
    "ACTIVE",
    "east",
)
#: 默认首登卡片标题与指引（运行日志不得落卡片文本）
_CARD_TEXTS: tuple[str, ...] = (
    "首次触达用户",
    "Authenticator 配置",
    "按指引绑定 K 账号",
    "阅读入职欢迎指引",
)


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个隐私用例独占空缓存、内存台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


@pytest.fixture
def runtime_logs() -> Iterator[list[str]]:
    """挂在 loguru 上的全链路日志采集器（覆盖所有模块的真实 logger 输出）。"""
    messages: list[str] = []

    def sink(message: Any) -> None:
        messages.append(str(message.record["message"]))

    sink_id = loguru_logger.add(sink, level="DEBUG")
    try:
        yield messages
    finally:
        loguru_logger.remove(sink_id)


def _obs_lines(messages: list[str]) -> list[str]:
    """筛出本请求的结构化观测日志行。"""
    return [line for line in messages if line.startswith(DEC_OBSERVE_TAG)]


def test_v3_is_in_default_api_log_force_paths() -> None:
    """默认配置把 ``/v3`` 与 ``/v1`` 一并放进忽略方法白名单的强制留痕前缀。"""
    assert "/v3" in settings.API_LOG_FORCE_PATHS
    assert "/v1" in settings.API_LOG_FORCE_PATHS


async def test_chat_privacy_boundaries_across_audit_logs_and_receipt(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    runtime_logs: list[str],
) -> None:
    """CHAT 成功请求：审计脱敏消息、运行日志无消息/卡片文本、回执无消息与事实原文。"""
    captured = capture_audits(monkeypatch)
    payload = chat_payload(selected_task_ref="t2")

    response = await post_dec(payload)

    expected = expected_chat_selected_body(CHAT_REQUEST_ID)
    assert response.status_code == 200
    assert response.json() == expected
    assert CHAT_MESSAGE not in response.text

    # 1) 审计：message 落掩码，无消息原文与员工事实明细
    assert len(captured) == 1
    record = captured[0]
    assert record["request_payload"]["body"]["message"] == _REDACTED
    audit_text = json.dumps(record, ensure_ascii=False, default=str)
    assert CHAT_MESSAGE not in audit_text
    assert_audit_omits(record, CHAT_MESSAGE)
    for value in _EMPLOYEE_VALUES:
        assert value not in audit_text, f"审计出现员工事实明细 {value!r}"

    # 2) 运行日志：一行观测 + 话术降级告警；不含消息、卡片文本与员工事实
    observation_lines = _obs_lines(runtime_logs)
    assert len(observation_lines) == 1, "每次请求只打一行观测日志"
    joined_logs = "\n".join(runtime_logs)
    assert CHAT_MESSAGE not in joined_logs
    for value in _EMPLOYEE_VALUES:
        assert value not in joined_logs, f"运行日志出现员工事实明细 {value!r}"
    for text in _CARD_TEXTS:
        assert text not in joined_logs, f"运行日志出现卡片文本 {text!r}"
    assert "request_id" in observation_lines[0]
    assert CHAT_REQUEST_ID in observation_lines[0]

    # 3) 幂等回执：只存响应体，无消息原文与事实明细
    row = dec_env.ledger.rows[(SCOPE_REQUEST, CHAT_REQUEST_ID)]
    receipt_text = json.dumps(row.result_ref, ensure_ascii=False, default=str)
    assert CHAT_MESSAGE not in receipt_text
    assert "message" not in row.result_ref["body"]
    for value in _EMPLOYEE_VALUES:
        assert value not in receipt_text, f"幂等回执出现员工事实明细 {value!r}"
    assert row.result_ref["body"] == expected


async def test_failed_signature_with_debug_enabled_never_logs_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    runtime_logs: list[str],
) -> None:
    """验签失败（DEBUG 开启）：运行日志只留摘要，正文原文与 message 不落日志。"""
    captured = capture_audits(monkeypatch)
    payload = chat_payload()
    body = encode_body(payload)
    headers = signed_headers(body, secret="wrong-secret")

    response = await post_dec(payload, body=body, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"request_id": CHAT_REQUEST_ID, "error": "INVALID_SIGNATURE"}
    assert len(_obs_lines(runtime_logs)) == 1, "失败请求同样收尾一行观测日志"
    joined_logs = "\n".join(runtime_logs)
    assert "验签失败" in joined_logs
    assert CHAT_MESSAGE not in joined_logs
    assert "请求体原文" not in joined_logs
    assert "wrong-secret" not in joined_logs
    for value in _EMPLOYEE_VALUES:
        assert value not in joined_logs

    assert len(captured) == 1
    record = captured[0]
    assert record["request_payload"]["body"]["message"] == _REDACTED
    assert_audit_omits(record, CHAT_MESSAGE, "wrong-secret")
    assert record["security_check"]["failure_code"] == "INVALID_SIGNATURE"
    assert record["client_id"] is not None
    assert len(record["security_check"]["headers_present"]) == len(SIGNATURE_HEADERS)


async def test_v3_request_is_audited_even_when_post_not_in_method_whitelist(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """``/v3`` 强制留痕：方法白名单不含 POST 时仍写一条审计。"""
    monkeypatch.setattr(settings, "API_LOG_RECORD_METHOD", ["GET"])
    monkeypatch.setattr(settings, "API_LOG_FORCE_PATHS", ["/v3"])
    captured = capture_audits(monkeypatch)

    response = await post_dec(home_payload())

    assert response.status_code == 200
    assert len(captured) == 1
    record = captured[0]
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["response_code"] == 200
    assert record["request_payload"]["body"]["request_id"] == REQUEST_ID
    assert record["request_payload"]["body"]["facts_ref"] == FACTS_REF_OPEN_FIRST
