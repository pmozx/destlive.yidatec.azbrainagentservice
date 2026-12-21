"""预测 03/04 出站编排：并行回查、单次超时、总预算内重试、业务码分流与错误优先级。

03 先查进程内快照缓存，未命中与 04 事实并发拉取；04 每次请求实拉、不跨请求缓存。
``gsi_contract._send`` 每次调用现签且不自动重试，重试只在本编排层发生：单次超时取
``DEC_HTTP_TIMEOUT_SECONDS``，仅网络 / 超时 / 5xx / 429 等暂时性失败在
``DEC_HTTP_MAX_RETRIES`` 次内指数退避重试；响应结构非法不重试也不写缓存。整次编排由
``DEC_TOTAL_BUDGET_SECONDS`` 的 ``asyncio.wait_for`` 包住，预算耗尽一律 503。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import ValidationError

from app.config.setting import settings
from app.core.clients import gsi_contract
from app.core.clients.gsi_contract import GsiContractError, GsiContractResponse
from app.core.logger import logger

from . import config_cache
from .observability import record_outbound_ms, record_retry
from .schema import (
    DecConfigNotFoundError,
    DecConfigSnapshot,
    DecFacts,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
)

#: 出站基座明确可重试的失败分类（网络 / 超时）
_RETRYABLE_OUTBOUND_CODES = frozenset({"GSI_TIMEOUT", "GSI_NETWORK_ERROR"})


def _is_retryable(exc: GsiContractError) -> bool:
    """按错误码判断能否在总预算内重试：仅网络 / 超时与 HTTP、业务码 5xx / 429 可重试。"""
    if exc.code in _RETRYABLE_OUTBOUND_CODES:
        return True
    for prefix in ("GSI_HTTP_", "GSI_BUSINESS_"):
        if exc.code.startswith(prefix):
            status_text = exc.code.removeprefix(prefix)
            return status_text.isdigit() and (
                int(status_text) >= 500 or int(status_text) == 429
            )
    return False


async def _sleep(seconds: float) -> None:
    """退避等待（单测可替换以跳过真实等待并断言退避序列）。"""
    await asyncio.sleep(seconds)


async def _run_attempts(
    call_once: Callable[[float], Awaitable[GsiContractResponse]],
) -> GsiContractResponse:
    """按退避策略执行一次回查：每次调用级超时，暂时性失败在总预算内再试。"""
    max_retries = max(0, int(settings.DEC_HTTP_MAX_RETRIES))
    backoff = max(0.0, float(settings.DEC_HTTP_RETRY_BACKOFF_SECONDS))
    attempt = 0
    while True:
        timeout = float(settings.DEC_HTTP_TIMEOUT_SECONDS)
        try:
            return await asyncio.wait_for(call_once(timeout), timeout=timeout)
        except TimeoutError:
            error = GsiContractError(
                "GSI_TIMEOUT",
                f"预测依赖回查超时（{timeout}s）。",
                retryable=True,
            )
        except GsiContractError as exc:
            error = exc
        if not _is_retryable(error) or attempt >= max_retries:
            raise error
        record_retry()
        delay = backoff * (2**attempt)
        if delay > 0:
            await _sleep(delay)
        attempt += 1


async def _fetch_config(config_version: str) -> DecConfigSnapshot:
    """回查 03 配置快照：业务码 404 → 404 领域异常，其余失败或结构非法 → 503。"""
    try:
        response = await _run_attempts(
            lambda timeout: gsi_contract.get_dec_config(config_version, timeout=timeout)
        )
    except GsiContractError as exc:
        logger.warning(
            "预测 03 配置回查失败：config_version={} code={} status={} business_code={}",
            config_version,
            exc.code,
            exc.status_code,
            exc.business_code,
        )
        if exc.business_code == 404:
            raise DecConfigNotFoundError() from exc
        raise DecServiceUnavailableError() from exc

    data = response.body.get("data") if isinstance(response.body, dict) else None
    if not isinstance(data, dict):
        logger.warning("预测 03 配置响应缺少 data 对象：config_version={}", config_version)
        raise DecServiceUnavailableError()
    try:
        return DecConfigSnapshot.model_validate(data)
    except ValidationError as exc:
        logger.warning(
            "预测 03 配置响应结构非法：config_version={} errors={}",
            config_version,
            exc.error_count(),
        )
        raise DecServiceUnavailableError() from exc


async def _fetch_facts(facts_ref: str) -> DecFacts:
    """实拉 04 事实快照：业务码 410 → 410 领域异常，其余失败或结构非法 → 503。"""
    try:
        response = await _run_attempts(
            lambda timeout: gsi_contract.get_dec_facts(facts_ref, timeout=timeout)
        )
    except GsiContractError as exc:
        logger.warning(
            "预测 04 事实回查失败：facts_ref={} code={} status={} business_code={}",
            facts_ref,
            exc.code,
            exc.status_code,
            exc.business_code,
        )
        if exc.business_code == 410:
            raise DecFactsExpiredError() from exc
        raise DecServiceUnavailableError() from exc

    data = response.body.get("data") if isinstance(response.body, dict) else None
    if not isinstance(data, dict):
        logger.warning("预测 04 事实响应缺少 data 对象：facts_ref={}", facts_ref)
        raise DecServiceUnavailableError()
    try:
        return DecFacts.model_validate(data)
    except ValidationError as exc:
        logger.warning(
            "预测 04 事实响应结构非法：facts_ref={} errors={}",
            facts_ref,
            exc.error_count(),
        )
        raise DecServiceUnavailableError() from exc


def _task_outcome(task: asyncio.Task[Any]) -> Any:
    """把已完成任务归一成结果或异常对象（主动取消按 503 处理）。"""
    if task.cancelled():
        return DecServiceUnavailableError()
    exc = task.exception()
    if exc is not None:
        return exc
    return task.result()


async def _gather_inputs(
    config_version: str,
    facts_ref: str,
) -> tuple[DecConfigSnapshot, DecFacts]:
    """并发回查 03/04 并按优先级归并错误：404 > 410 > 503。"""
    config_task = asyncio.create_task(
        config_cache.get_or_load(config_version, lambda: _fetch_config(config_version))
    )
    facts_task = asyncio.create_task(_fetch_facts(facts_ref))
    tasks: dict[asyncio.Task[Any], str] = {config_task: "config", facts_task: "facts"}
    pending: set[asyncio.Task[Any]] = set(tasks)
    outcomes: dict[str, Any] = {}
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                outcomes[tasks[task]] = _task_outcome(task)
            if isinstance(outcomes.get("config"), DecConfigNotFoundError):
                # 03 版本不存在比事实过期更根本：立即胜出，取消仍在途的另一路
                break
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    config_outcome = outcomes.get("config")
    facts_outcome = outcomes.get("facts")
    if isinstance(config_outcome, DecConfigNotFoundError):
        raise config_outcome
    if isinstance(facts_outcome, DecFactsExpiredError):
        raise facts_outcome
    if isinstance(config_outcome, BaseException):
        raise DecServiceUnavailableError() from config_outcome
    if isinstance(facts_outcome, BaseException):
        raise DecServiceUnavailableError() from facts_outcome
    if not isinstance(config_outcome, DecConfigSnapshot) or not isinstance(facts_outcome, DecFacts):
        raise DecServiceUnavailableError()
    return config_outcome, facts_outcome


async def load_decision_inputs(
    config_version: str,
    facts_ref: str,
    *,
    budget_seconds: float | None = None,
) -> tuple[DecConfigSnapshot, DecFacts]:
    """在总预算内并行加载 03 配置快照与 04 事实快照，并校验两者配置版本一致。

    03 优先命中进程内缓存；04 每次实拉。错误优先级：03 业务 404 → ``DecConfigNotFoundError``；
    否则 04 业务 410 → ``DecFactsExpiredError``；其余依赖失败、响应结构非法或总预算耗尽 →
    ``DecServiceUnavailableError``。两路都成功后校验 ``facts.config_version``，不一致抛
    ``DecVersionMismatchError``。

    Args:
        config_version: 请求配置版本（64 位小写十六进制）。
        facts_ref: 事实快照引用（UUID）。
        budget_seconds: 本次编排总预算（秒）；不传沿用 ``DEC_TOTAL_BUDGET_SECONDS``。

    Returns:
        tuple[DecConfigSnapshot, DecFacts]: 配置快照与通过版本校验的事实快照。

    Raises:
        DecConfigNotFoundError: 03 返回业务码 404。
        DecFactsExpiredError: 04 返回业务码 410。
        DecVersionMismatchError: 04 事实的配置版本与请求不一致。
        DecServiceUnavailableError: 其余依赖失败、结构非法或总预算耗尽。
    """
    budget = float(settings.DEC_TOTAL_BUDGET_SECONDS if budget_seconds is None else budget_seconds)
    started_at = time.monotonic()
    try:
        try:
            snapshot, facts = await asyncio.wait_for(
                _gather_inputs(config_version, facts_ref),
                timeout=budget,
            )
        except TimeoutError as exc:
            logger.warning(
                "预测依赖回查总预算耗尽：config_version={} facts_ref={} budget={}s",
                config_version,
                facts_ref,
                budget,
            )
            raise DecServiceUnavailableError() from exc
        if facts.config_version != config_version:
            logger.warning(
                "预测 04 事实配置版本不一致：expected={} actual={} facts_ref={}",
                config_version,
                facts.config_version,
                facts_ref,
            )
            raise DecVersionMismatchError()
        return snapshot, facts
    finally:
        record_outbound_ms((time.monotonic() - started_at) * 1000.0)


async def load_facts_snapshot(
    facts_ref: str,
    *,
    budget_seconds: float | None = None,
) -> DecFacts:
    """在总预算内实拉 04 事实快照（02 回放专用：只查 04，不查 03、不做版本校验）。

    Args:
        facts_ref: 事实快照引用（UUID）。
        budget_seconds: 本次回查总预算（秒）；不传沿用 ``DEC_TOTAL_BUDGET_SECONDS``。

    Returns:
        DecFacts: 通过结构校验的事实快照；周期与版本比对由调用方按回放口径完成。

    Raises:
        DecFactsExpiredError: 04 返回业务码 410。
        DecServiceUnavailableError: 其余依赖失败、响应结构非法或总预算耗尽。
    """
    budget = float(settings.DEC_TOTAL_BUDGET_SECONDS if budget_seconds is None else budget_seconds)
    started_at = time.monotonic()
    try:
        return await asyncio.wait_for(_fetch_facts(facts_ref), timeout=budget)
    except TimeoutError as exc:
        logger.warning(
            "预测 04 事实回查总预算耗尽：facts_ref={} budget={}s",
            facts_ref,
            budget,
        )
        raise DecServiceUnavailableError() from exc
    finally:
        record_outbound_ms((time.monotonic() - started_at) * 1000.0)
