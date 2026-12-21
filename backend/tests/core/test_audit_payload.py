"""审计载荷落库口径：出入参完整记录，只保留键名脱敏这一条硬边界。

曾经这里有 2000 字符上限：长字段被压成「前缀...(已截断, 原长 N 字符)」的残句，字段一多整段
结构再退化成 ``{"_truncated": true, "preview": ...}``——最需要复盘的长问题、长回答、引用数组
恰恰看不到（#07 / #12 时延排查就卡在这）。这组用例锁住三件事：完整落库、脱敏仍在、文件内容不入库。
"""

import io
import json
import time
from typing import Any

import pytest
from fastapi import Response
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import FormData, UploadFile

from app.config.setting import settings
from app.core import router_class
from app.core.router_class import (
    _REDACTED,
    _build_log_data,
    _extract_request_payload,
    _extract_response_json,
    _record_failure,
    _record_success,
    _write_api_log_async,
    set_audit_redact_keys,
)
from tests.support import make_request

#: 足够越过历史 2000 上限、又不至于让用例跑不动的长文本
LONG: str = "答" * 20_000


def _captured_writes(monkeypatch: pytest.MonkeyPatch) -> list[router_class.ApiLogRecord]:
    """把落库派发换成收集：只看审计组装出的记录，不碰数据库。"""
    captured: list[router_class.ApiLogRecord] = []
    monkeypatch.setattr(router_class, "_schedule_write", captured.append)
    return captured


async def test_long_field_lands_verbatim() -> None:
    """两万字符的单字段原样落库：既没有截断后缀，也没有截断骨架。"""
    payload = await _extract_request_payload(make_request(body=json.dumps({"answer": LONG}).encode()))

    assert payload["body"]["answer"] == LONG
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "已截断" not in dumped
    assert "_truncated" not in dumped


async def test_deep_nested_payload_and_references_stay_intact() -> None:
    """引用数组这类深层结构整份保留，键值对不缺、内容也不是残句。"""
    body = {
        "messages": [{"role": "user", "content": LONG}],
        "documents": [{"record_id": f"rec-{i}", "content": LONG} for i in range(5)],
    }

    payload = await _extract_request_payload(make_request(body=json.dumps(body).encode()))

    assert payload["body"]["messages"][0]["content"] == LONG
    assert [doc["record_id"] for doc in payload["body"]["documents"]] == [f"rec-{i}" for i in range(5)]
    assert all(doc["content"] == LONG for doc in payload["body"]["documents"])


async def test_deep_sensitive_keys_are_still_masked() -> None:
    """去掉上限不代表去掉脱敏：嵌套多深的敏感键都不落明文，非敏感键不受影响。"""
    body = {
        "user": {"password": "p@ssw0rd", "name": "张三"},
        "items": [{"api_key": "sk-abcdef", "title": "知识"}],
        "authorization": {"token": "bearer-secret"},
        "trace": {"inner": {"secret": "s"}},
    }

    payload = await _extract_request_payload(make_request(body=json.dumps(body).encode()))

    assert payload["body"]["user"] == {"password": _REDACTED, "name": "张三"}
    assert payload["body"]["items"][0] == {"api_key": _REDACTED, "title": "知识"}
    assert payload["body"]["authorization"] == _REDACTED
    assert payload["body"]["trace"]["inner"]["secret"] == _REDACTED
    assert "p@ssw0rd" not in json.dumps(payload, ensure_ascii=False)


async def test_non_json_text_body_lands_verbatim() -> None:
    """非 JSON 但可解码的正文按原文记录，不做长度裁剪。"""
    raw = f"plain-text-body:{'x' * 5000}"

    payload = await _extract_request_payload(make_request(body=raw.encode(), content_type="text/plain"))

    assert payload["body"] == raw


async def test_query_and_path_params_lands_whole() -> None:
    """游标这类长查询串要能定位问题，不能被压成半截。"""
    cursor = "c" * 5000
    request = make_request(
        path="/v1/knowledge/documents",
        query_string=f"cursor={cursor}&page_no=2",
        path_params={"job_id": "job-1"},
    )

    payload = await _extract_request_payload(request)

    assert payload["query"] == {"cursor": cursor, "page_no": "2"}
    assert payload["path_params"] == {"job_id": "job-1"}


async def test_parsed_form_keeps_fields_and_drops_file_content() -> None:
    """业务解析过表单：非文件字段完整保留（键名仍脱敏），上传文件只留字段名级别的痕迹。"""
    request = make_request(body=b"", content_type="multipart/form-data; boundary=x")
    request._form = FormData(  # noqa: SLF001 等价于业务调用过 request.form() 后的缓存
        [
            ("remark", LONG),
            ("password", "p@ssw0rd"),
            ("file", UploadFile(file=io.BytesIO(b"RAW-FILE-BYTES"), filename="big.pdf")),
        ]
    )

    payload = await _extract_request_payload(request)

    assert payload["form"]["remark"] == LONG
    assert payload["form"]["password"] == _REDACTED
    assert "file" not in payload["form"]
    assert "RAW-FILE-BYTES" not in json.dumps(payload, ensure_ascii=False)


async def test_unparsed_form_records_metadata_only() -> None:
    """业务没读表单时不主动解析：审计只记元信息，不为一条日志把上传体读进内存。"""
    request = make_request(body=b"", content_type="multipart/form-data; boundary=x")

    payload = await _extract_request_payload(request)

    assert set(payload["form"]) == {"content_type", "content_length", "note"}
    assert payload["form"]["content_type"] == "multipart/form-data; boundary=x"


async def test_json_response_lands_whole_and_masked() -> None:
    """长回答与令牌字段同时存在时：回答完整、令牌不落明文。"""
    response = Response(
        content=json.dumps({"answer": LONG, "access_token": "tok-1"}).encode(),
        media_type="application/json",
    )

    data = _extract_response_json(response)

    assert data["answer"] == LONG
    assert data["access_token"] == _REDACTED


def test_non_json_response_is_not_collected() -> None:
    """文件流、SSE 这类非 JSON 响应继续不采集。"""
    assert _extract_response_json(Response(content=b"hello", media_type="text/plain")) is None


def test_streaming_response_without_body_is_not_collected() -> None:
    """流式响应没有一次性 ``body`` 属性：不采集，也不因此报错。"""
    response = Response(content=b'{"a":1}', media_type="application/json")
    del response.body

    assert _extract_response_json(response) is None


async def test_request_query_lands_whole_and_empty_is_none() -> None:
    """审计行的查询串写全；无查询串记 ``None`` 而不是空串。"""
    cursor = "c" * 5000
    with_query = await _build_log_data(
        make_request(query_string=f"cursor={cursor}"),
        status=0,
        response_code=200,
        description="",
        response_json=None,
        start=time.perf_counter(),
    )
    without_query = await _build_log_data(
        make_request(),
        status=0,
        response_code=200,
        description="",
        response_json=None,
        start=time.perf_counter(),
    )

    assert with_query["request_query"] == f"cursor={cursor}"
    assert without_query["request_query"] is None


async def test_failure_record_keeps_whole_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败记录带上游原始错误全文，而不是截断后的尾巴。"""
    captured = _captured_writes(monkeypatch)
    message = f"上游返回非法 JSON：\n{'y' * 20_000}"

    await _record_failure(make_request(), RuntimeError(message), time.perf_counter())

    assert len(captured) == 1
    assert captured[0]["response_json"] == {"error": message}
    assert captured[0]["status"] == 1


async def test_audit_collection_failure_does_not_break_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """采集环节出错只留应用日志：不派发落库，更不把异常抛给业务响应。"""
    captured = _captured_writes(monkeypatch)

    async def _boom(*args: Any, **kwargs: Any) -> router_class.ApiLogRecord:
        raise RuntimeError("审计采集失败")

    monkeypatch.setattr(router_class, "_build_log_data", _boom)

    await _record_success(make_request(), Response(), time.perf_counter())
    await _record_failure(make_request(), RuntimeError("业务异常"), time.perf_counter())

    assert captured == []


async def test_audit_write_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """落库出错同样吞掉：审计表写不进去不能影响业务（FR-AUD-05）。"""
    record = await _build_log_data(
        make_request(),
        status=0,
        response_code=200,
        description="",
        response_json=None,
        start=time.perf_counter(),
    )

    class _BrokenSession:
        async def __aenter__(self) -> None:
            raise RuntimeError("审计库不可写")

        async def __aexit__(self, *exc: object) -> bool:
            return False

    monkeypatch.setattr(router_class, "async_session_factory", _BrokenSession)

    await _write_api_log_async(record)


def test_no_payload_size_knob_or_truncation_helper_remains() -> None:
    """上限开关与三套截断辅助函数一并删除，且不留「设为 0 即不限制」的兼容口径。"""
    assert not hasattr(settings, "API_LOG_MAX_PAYLOAD")
    for name in ("_truncate", "_truncate_strings", "_limit_json"):
        assert not hasattr(router_class, name), name


async def test_request_scoped_redact_keys_mask_problem_only() -> None:
    """请求级脱敏键：只让本请求指定键落 ``******``，不污染全局敏感键表。"""
    request = make_request(
        body=json.dumps({"request_id": "req-1", "problem": "VPN-连接失败-机密", "user_id": "u-1"}).encode()
    )
    set_audit_redact_keys(request, ["Problem"])

    payload = await _extract_request_payload(request)

    assert payload["body"]["problem"] == _REDACTED
    assert payload["body"]["request_id"] == "req-1"
    assert payload["body"]["user_id"] == "u-1"
    assert "VPN" not in json.dumps(payload, ensure_ascii=False)
    assert "problem" not in router_class._SENSITIVE_KEYS


async def test_request_without_redact_keys_keeps_problem_verbatim() -> None:
    """未设置请求级脱敏键：``problem`` 与改动前一样按普通字段原样留库。"""
    request = make_request(body=json.dumps({"problem": "VPN-连接失败-机密"}).encode())

    payload = await _extract_request_payload(request)

    assert payload["body"]["problem"] == "VPN-连接失败-机密"


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"not-json-secret", "text/plain"),
        (b"not-json-secret", "application/json"),
        (b'"secret-string"', "application/json"),
        (b"123", "application/json"),
        (b"null", "application/json"),
    ],
)
async def test_request_scoped_redact_keys_mask_unstructured_body(
    body: bytes, content_type: str
) -> None:
    """请求级脱敏键下：非 JSON 正文与无可脱敏键的 JSON 标量整段落掩码。"""
    request = make_request(body=body, content_type=content_type)
    set_audit_redact_keys(request, ["problem"])

    payload = await _extract_request_payload(request)

    assert payload == {"body": _REDACTED}


async def test_request_scoped_redact_keys_validation_failure_audit_omits_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """请求级脱敏下 400 校验失败审计：描述用安全摘要，不带 Pydantic input 原文，problem 仍脱敏。"""
    captured = _captured_writes(monkeypatch)
    secret = "VPN-连接失败-机密问题原文"
    request = make_request(body=json.dumps({"request_id": "req-1", "problem": secret}).encode())
    set_audit_redact_keys(request, ["problem"])
    exc = RequestValidationError(
        [
            {
                "type": "string_type",
                "loc": ("body", "problem"),
                "msg": "Input should be a valid string",
                "input": secret,
            }
        ]
    )

    await _record_failure(request, exc, time.perf_counter())

    message = "problem 无效：Input should be a valid string"
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == message
    assert record["response_json"] == {"error": message}
    assert record["request_payload"] == {
        "body": {"request_id": "req-1", "problem": _REDACTED}
    }
    assert secret not in json.dumps(record, ensure_ascii=False)
