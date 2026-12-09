"""契约 #16 流式问答（POST /v1/chat/completions/stream，SSE 协议 v2）。

验收断言：

1. 帧序固定：``meta → stage(retrieving) → stage(retrieved) → stage(generating) → delta* →
   citations → done``；``citations`` 只含模型实际引用的展示条目；
2. ``done`` = #14 响应字段 + ``used_citation_indexes`` + ``protocol_version``，且
   ``used_citation_indexes`` 与落库终稿的 ``[n]`` 一致；``source_snapshots`` 覆盖全部来源；
3. 台账与 #15：正常结束记 ``succeeded``（``result_ref`` 不含正文），#15 查回 ``completed``
   并从消息表补回答案；同 ID 同正文重试回首次回执（JSON + ``X-Idempotent-Replay``）；
4. 首帧前失败（非数字用户 400、他人会话 404）直接抛契约错误，不产生帧；
5. 流中失败：``error`` 帧用契约错误码收尾并记台账 ``failed``，一条消息都不落库；
6. 断线续跑：只取 ``meta`` 就关闭响应帧流，后台任务仍生成到落库，#15 可查回执；
7. HTTP 层：签名请求回 ``text/event-stream`` + ``X-Stream-Version: 2``，``delta`` 帧带
   递增 ``id:``；首帧前失败与重试回放都是 JSON（不是 SSE），验签失败 401 同理。

数据装置与 ``test_chat_stream.py`` 共用 ``chat_support``：契约与管理端验的是同一轮编排。
"""

import asyncio
import json
import time
import uuid
from typing import Any

import pytest
from fastapi.responses import JSONResponse

from app.config.setting import settings
from app.core.database import async_session_factory
from app.core.security_signature import build_signed_headers
from app.modules.kb.chat_session.service import KbChatSessionService
from app.modules.system.request_log.service import (
    STATUS_FAILED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    SystemRequestLogService,
)
from app.modules_api.base.errors import INTERNAL_ERROR, INVALID_REQUEST, NOT_FOUND, ContractApiError
from app.modules_api.kb.chat import service as chat_api
from app.modules_api.kb.chat.schema import ChatCompletionStreamRequest, ChatRequestResultRequest

from tests.modules.kb.chat_support import (
    CONTENT,
    drop_sessions,
    foreign_session,
    hit,
    stub_search,
    stub_stream,
)
from tests.modules.kb.search_support import TENANT, USER_ID, cleanup, entry, ready, team
from tests.support import call_sse, make_request

STREAM_PATH = "/v1/chat/completions/stream"


def _payload(
    session_id: str,
    *,
    request_id: str | None = None,
    user_id: str = str(USER_ID),
    question: str = "如何申请 VPN？",
) -> dict[str, Any]:
    """一份能通过 Schema 校验的 #16 正文（与 #14 同口径，只是没有 ``stream``）。"""
    now = int(time.time() * 1000)
    return {
        "request_id": request_id or f"stream-{uuid.uuid4().hex[:12]}",
        "tenant_id": TENANT,
        "user_id": user_id,
        "session_id": session_id,
        "question": question,
        "prompt_text": "仅依据本轮证据回答。",
        "model_key": "default",
        "authorization": {
            "scope_id": f"scope-{uuid.uuid4().hex[:8]}",
            "issued_at": now - 1_000,
            "expires_at": now + 60_000,
        },
        "options": {"language": "zh-CN", "max_output_tokens": 512},
    }


async def _open(data: dict[str, Any]):
    """调服务层开流：请求对象只用来提供原始正文摘要（幂等键）。"""
    raw = json.dumps(data, ensure_ascii=False).encode()
    return await chat_api.create_completion_stream(
        make_request(body=raw), ChatCompletionStreamRequest.model_validate(data)
    )


async def _signed_post(data: dict[str, Any], *, signed: bool = True):
    """走真实 HTTP 栈调 #16：返回 ``(response, frames)``；每次换 nonce，重试只复用正文。"""
    raw = json.dumps(data, ensure_ascii=False).encode()
    headers: dict[str, str] = {}
    if signed:
        headers = build_signed_headers(
            settings.CONTRACT_V1_SHARED_SECRET,
            client_id=settings.CONTRACT_V1_CLIENT_ID,
            method="POST",
            path=STREAM_PATH,
            body=raw,
            nonce=f"stream-{uuid.uuid4().hex}",
        )
    return await call_sse("POST", STREAM_PATH, body=raw, headers=headers)


async def _collect(frames) -> list[dict[str, Any]]:
    """把帧流读到底：读完即代表后台泵已收尾（结束哨兵在收尾之后）。"""
    out: list[dict[str, Any]] = []
    async for frame in frames:
        out.append(frame)
    return out


async def _owned_session() -> str:
    """造一条属于测试用户的会话（#16 要求 session_id 必须已存在）。"""
    async with async_session_factory() as db, db.begin():
        record = await KbChatSessionService(db).create_owned(user_id=USER_ID)
    return record.session_id


async def _query_result(target_request_id: str, *, user_id: str = str(USER_ID)) -> Any:
    """按 #15 口径查回执（查询正文的 request_id 是本次查询的新 ID）。"""
    now = int(time.time() * 1000)
    payload = ChatRequestResultRequest.model_validate(
        {
            "request_id": f"query-{uuid.uuid4().hex[:12]}",
            "tenant_id": TENANT,
            "user_id": user_id,
            "authorization": {
                "scope_id": f"scope-{uuid.uuid4().hex[:8]}",
                "issued_at": now - 1_000,
                "expires_at": now + 60_000,
            },
        }
    )
    return await chat_api.query_request_result(target_request_id, payload)


async def _wait_finished(request_id: str) -> Any:
    """等后台泵收尾：断线续跑用完这一轮以后，台账不应再是 running。"""
    record = None
    for _ in range(100):
        record = await SystemRequestLogService().lookup(request_id)
        if record is not None and record.status != STATUS_RUNNING:
            return record
        await asyncio.sleep(0.05)
    return record


async def test_stream_contract_frames_done_payload_and_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """有证据：帧序、引用只含已引用条目、done 是 #14 字段 + 协议增量、#15 可查回执。"""
    await ready()
    team_id, group_code = await team(members=[USER_ID])
    publication_id, record_id = await entry(
        team=group_code, chunks=[{"seq": 1, "heading": "开通流程", "content": CONTENT}]
    )
    # 第二条证据只进上下文（source_snapshots），正文没有 [2]，因此不该出现在 citations 里
    other_publication_id, other_record_id = await entry(
        team=group_code, chunks=[{"seq": 1, "heading": "账号回收", "content": CONTENT}]
    )
    deltas = ["按 [1] 在服务台提交申请，", "由负责人开通账号。"]
    stub_search(monkeypatch, [hit(publication_id, record_id), hit(other_publication_id, other_record_id)])
    stub_stream(monkeypatch, deltas)
    session_id = await _owned_session()
    try:
        data = _payload(session_id)
        frames = await _collect(await _open(data))
        events = [frame["event"] for frame in frames]
        assert events == ["meta", "stage", "stage", "stage", "delta", "delta", "citations", "done"]

        stages = [frame["data"] for frame in frames if frame["event"] == "stage"]
        assert [item["phase"] for item in stages] == ["retrieving", "retrieved", "generating"]
        assert stages[1]["hit_count"] == 2

        meta = frames[0]["data"]
        assert meta["protocol_version"] == 2
        assert meta["request_id"] == data["request_id"]

        citations = next(frame["data"] for frame in frames if frame["event"] == "citations")["citations"]
        # 展示条目：只给编号/标题/摘要/页码/预览地址；未引用的第 2 条不出现
        assert [item["index"] for item in citations] == [1]
        assert set(citations[0]) == {"index", "title", "summary", "page", "preview_url"}

        done = next(frame["data"] for frame in frames if frame["event"] == "done")
        assert done["request_id"] == data["request_id"]
        assert done["status"] == "completed"
        assert done["authorization_scope_id"] == data["authorization"]["scope_id"]
        assert done["answer"] == "".join(deltas)
        assert done["finish_reason"] == "stop"
        assert [item["chunk_id"] for item in done["citations"]] == [f"{record_id}:1"]
        # 来源快照覆盖进入上下文的全部来源（含未被引用的那条）
        assert {item["publication_id"] for item in done["source_snapshots"]} == {
            publication_id,
            other_publication_id,
        }
        assert done["used_citation_indexes"] == [1]
        assert done["protocol_version"] == 2

        # 台账只存回执除正文外的字段（DR-08）；#15 从消息表补回答案
        record = await _wait_finished(data["request_id"])
        assert record.status == STATUS_SUCCEEDED
        assert record.result is not None
        assert "answer" not in record.result

        result = await _query_result(data["request_id"])
        assert result.status == "completed"
        assert result.result_visible is True
        assert result.result.answer == "".join(deltas)
        assert [item.index for item in result.result.citations] == [1]

        # 同 ID 同正文重试：回放首次 JSON 回执，不重放 SSE 字节
        replayed = await _open(data)
        assert isinstance(replayed, JSONResponse)
        assert replayed.status_code == 200
        assert replayed.headers["X-Idempotent-Replay"] == "true"
        replayed_body = json.loads(replayed.body)
        assert replayed_body["request_id"] == data["request_id"]
        assert replayed_body["answer"] == "".join(deltas)
    finally:
        await drop_sessions([session_id])
        await cleanup([publication_id, other_publication_id], [team_id])


async def test_stream_contract_rejects_bad_identity_before_frames() -> None:
    """非数字 ``user_id``：首帧前 400 ``INVALID_REQUEST``（不占幂等键、不建台账）。"""
    await ready()
    session_id = await _owned_session()
    try:
        with pytest.raises(ContractApiError) as exc_info:
            await _open(_payload(session_id, user_id="user-demo"))
        assert exc_info.value.code == INVALID_REQUEST
    finally:
        await drop_sessions([session_id])


async def test_stream_contract_rejects_foreign_session_before_frames() -> None:
    """他人会话：首帧前 404（与「不存在」同一出口），台账收尾为 failed。"""
    await ready()
    session_id = await foreign_session()
    try:
        data = _payload(session_id)
        with pytest.raises(ContractApiError) as exc_info:
            await _open(data)
        assert exc_info.value.code == NOT_FOUND
        record = await _wait_finished(data["request_id"])
        assert record.status == STATUS_FAILED
        assert record.error_code == NOT_FOUND
    finally:
        await drop_sessions([session_id])


async def test_stream_contract_error_frame_maps_contract_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """流中首字超时：``error`` 帧用契约码收尾、台账记 failed、一条消息都不落库。"""
    await ready()
    team_id, group_code = await team(members=[USER_ID])
    publication_id, record_id = await entry(
        team=group_code, chunks=[{"seq": 1, "heading": "开通流程", "content": CONTENT}]
    )
    monkeypatch.setattr(settings, "KB_LLM_FIRST_TOKEN_TIMEOUT", 0.05)
    stub_search(monkeypatch, [hit(publication_id, record_id)])
    stub_stream(monkeypatch, ["太慢了"], delay=1.0)
    session_id = await _owned_session()
    try:
        data = _payload(session_id)
        frames = await _collect(await _open(data))
        assert frames[-1]["event"] == "error"
        assert "done" not in [frame["event"] for frame in frames]
        error = frames[-1]["data"]
        assert error["code"] == INTERNAL_ERROR
        assert error["retryable"] is True

        record = await _wait_finished(data["request_id"])
        assert record.status == STATUS_FAILED
        assert record.error_code == INTERNAL_ERROR

        result = await _query_result(data["request_id"])
        assert result.status == "failed"
        assert result.error is not None and result.error.code == INTERNAL_ERROR
    finally:
        await drop_sessions([session_id])
        await cleanup([publication_id], [team_id])


async def test_stream_contract_disconnect_keeps_generating(monkeypatch: pytest.MonkeyPatch) -> None:
    """断线续跑：只取首帧就关闭响应帧流，后台任务仍完成生成与落库，#15 可查回执。"""
    await ready()
    team_id, group_code = await team(members=[USER_ID])
    publication_id, record_id = await entry(
        team=group_code, chunks=[{"seq": 1, "heading": "开通流程", "content": CONTENT}]
    )
    deltas = ["按 [1] 在服务台提交申请，", "由负责人开通账号。"]
    stub_search(monkeypatch, [hit(publication_id, record_id)])
    stub_stream(monkeypatch, deltas)
    session_id = await _owned_session()
    try:
        data = _payload(session_id)
        frames = await _open(data)
        assert not isinstance(frames, JSONResponse)
        iterator = frames.__aiter__()
        first = await iterator.__anext__()
        assert first["event"] == "meta"
        await iterator.aclose()  # 客户端断开：响应帧流被关闭

        record = await _wait_finished(data["request_id"])
        assert record is not None and record.status == STATUS_SUCCEEDED

        result = await _query_result(data["request_id"])
        assert result.status == "completed"
        assert result.result_visible is True
        assert result.result.answer == "".join(deltas)
    finally:
        await drop_sessions([session_id])
        await cleanup([publication_id], [team_id])


async def test_stream_contract_http_sse_frames_and_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP 层：SSE 媒体类型与版本头、``delta`` 帧的 ``id:``，同正文重试回放 JSON。"""
    await ready()
    team_id, group_code = await team(members=[USER_ID])
    publication_id, record_id = await entry(
        team=group_code, chunks=[{"seq": 1, "heading": "开通流程", "content": CONTENT}]
    )
    deltas = ["按 [1] 在服务台提交申请，", "由负责人开通账号。"]
    stub_search(monkeypatch, [hit(publication_id, record_id)])
    stub_stream(monkeypatch, deltas)
    session_id = await _owned_session()
    try:
        data = _payload(session_id)
        response, frames = await _signed_post(data)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["X-Stream-Version"] == "2"
        deltas_frames = [frame for frame in frames if frame["event"] == "delta"]
        assert [frame.get("id") for frame in deltas_frames] == ["1", "2"]

        replayed, replay_frames = await _signed_post(data)
        assert replayed.status_code == 200
        assert replayed.headers["X-Idempotent-Replay"] == "true"
        assert replayed.headers["content-type"].startswith("application/json")
        assert replay_frames == []
        assert json.loads(replayed.text)["answer"] == "".join(deltas)
    finally:
        await drop_sessions([session_id])
        await cleanup([publication_id], [team_id])


async def test_stream_contract_http_errors_are_json() -> None:
    """验签失败 401、他人会话 404：都是契约错误体 JSON，不进制稿帧流。"""
    await ready()
    session_id = await foreign_session()
    try:
        data = _payload(session_id)
        rejected, _ = await _signed_post(data, signed=False)
        assert rejected.status_code == 401
        assert json.loads(rejected.text)["error"]["code"] == "UNAUTHORIZED"

        missing, _ = await _signed_post(data)
        assert missing.status_code == 404
        assert missing.headers["content-type"].startswith("application/json")
        error = json.loads(missing.text)["error"]
        assert error["code"] == NOT_FOUND
        assert error["retryable"] is False
    finally:
        await drop_sessions([session_id])
