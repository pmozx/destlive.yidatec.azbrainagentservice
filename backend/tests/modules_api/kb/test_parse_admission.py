"""`#01` 受理名额：满额立刻 429，名额随受理结束（含失败）归还。

受理段（校验 + 拉原件 + 建任务行）含一次外部下载，排队会把积压藏进连接池，
所以这里锁的是「不排队、直接可重试」这一口径，而不是吞吐。
"""

import asyncio

import pytest

from app.config.setting import settings
from app.modules.kb.parse_job.service import ParseJobSnapshot
from app.modules_api.base.errors import INVALID_REQUEST, RATE_LIMITED, ContractApiError
from app.modules_api.kb.parse import service as parse_service
from app.modules_api.kb.parse.schema import ParseJobRequest


def _payload(job_id: str) -> ParseJobRequest:
    """构造最小合法 `#01` 请求体：受理名额与下载地址、落库字段都无关。"""
    return ParseJobRequest(
        job_id=job_id,
        doc_id="doc-001",
        version_id="v1",
        file_url="http://127.0.0.1:9/vpn.md",
        file_name="vpn-guide.md",
        options={"chunk": True, "language": "zh"},
        tenant_id="gsi-default",
        resource_type="document",
        metadata={},
        file_size=1024,
    )


def _stub_steps(monkeypatch, fetch) -> None:
    """把受理三件套替成内存桩：名额判定不依赖真实下载与数据库。"""
    monkeypatch.setattr(parse_service, "validate_file_request", lambda payload: None)
    monkeypatch.setattr(parse_service, "fetch_file", fetch)

    async def _create(payload: ParseJobRequest) -> tuple[ParseJobSnapshot, bool]:
        return ParseJobSnapshot(job_id=payload.job_id, status="queued", progress=0, file_meta={}), True

    monkeypatch.setattr(parse_service, "create_parse_job_record", _create)


async def test_full_slots_raise_rate_limited_instead_of_queueing(monkeypatch) -> None:
    """名额满时第二个请求立刻 429（retryable），而不是排队等第一次下载结束。"""
    monkeypatch.setattr(settings, "PARSE_MAX_INFLIGHT_SUBMITS", 1)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_fetch(url: str) -> bytes:
        entered.set()
        await release.wait()
        return b"content"

    _stub_steps(monkeypatch, _slow_fetch)
    first = asyncio.create_task(parse_service.accept_parse_job(_payload("parse-first")))
    await entered.wait()

    with pytest.raises(ContractApiError) as exc_info:
        await parse_service.accept_parse_job(_payload("parse-second"))
    assert exc_info.value.code == RATE_LIMITED
    assert exc_info.value.status_code == 429
    assert exc_info.value.retryable is True

    release.set()
    snapshot, created, content = await first
    assert (snapshot.job_id, created, content) == ("parse-first", True, b"content")


async def test_slot_is_released_after_each_accept(monkeypatch) -> None:
    """串行受理多次都能拿到名额：释放走 finally，不只在成功路径上归还。"""
    monkeypatch.setattr(settings, "PARSE_MAX_INFLIGHT_SUBMITS", 1)

    async def _fetch(url: str) -> bytes:
        return b"content"

    _stub_steps(monkeypatch, _fetch)
    for index in range(3):
        snapshot, _, _ = await parse_service.accept_parse_job(_payload(f"parse-{index}"))
        assert snapshot.job_id == f"parse-{index}"


async def test_failed_accept_releases_slot(monkeypatch) -> None:
    """下载失败也要归还名额：否则一次坏地址就把受理口永久占死。"""
    monkeypatch.setattr(settings, "PARSE_MAX_INFLIGHT_SUBMITS", 1)

    async def _broken_fetch(url: str) -> bytes:
        raise ContractApiError(INVALID_REQUEST, "file_url 无法访问。")

    _stub_steps(monkeypatch, _broken_fetch)
    with pytest.raises(ContractApiError):
        await parse_service.accept_parse_job(_payload("parse-bad"))

    async def _fetch(url: str) -> bytes:
        return b"content"

    monkeypatch.setattr(parse_service, "fetch_file", _fetch)
    snapshot, _, _ = await parse_service.accept_parse_job(_payload("parse-ok"))
    assert snapshot.job_id == "parse-ok"


async def test_non_positive_limit_still_allows_one_submit(monkeypatch) -> None:
    """上限配成 0 或负数按 1 处理：受理口不因误配直接关死。"""
    monkeypatch.setattr(settings, "PARSE_MAX_INFLIGHT_SUBMITS", 0)

    async def _fetch(url: str) -> bytes:
        return b"content"

    _stub_steps(monkeypatch, _fetch)
    snapshot, _, _ = await parse_service.accept_parse_job(_payload("parse-zero"))
    assert snapshot.job_id == "parse-zero"
