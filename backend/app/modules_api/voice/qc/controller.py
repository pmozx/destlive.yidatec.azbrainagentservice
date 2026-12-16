"""`/v1` 语音质检接口（qc01 批量提交 + qc02 状态查询 + qc06 单规则试跑）：controller 只做参数接收、调 service、包响应。"""

from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, Request, status
from fastapi.responses import JSONResponse

from app.utils.common_util import canonical_json_sha256

from ...base.common import make_contract_router
from ...base.deps import idempotent_guard, record_receipt, replay_response
from ...base.idempotency import (
    SCOPE_EVENT,
    SCOPE_JOB,
    SCOPE_REQUEST,
    Reservation,
    extract_biz_id,
    release,
    reserve,
)
from .schema import (
    QcBatchReceipt,
    QcBatchRequest,
    QcJobStatusReceipt,
    QcJobStatusResponse,
    QcNotFoundResponse,
    QcRuleTestReceipt,
    QcRuleTestRequest,
    QcRuleTestResponse,
)
from .service import (
    accept_qc_batch,
    qc_idempotency_payload,
    qc_job_exists,
    qc_rule_test_idempotency_payload,
    query_qc_job_status,
    run_qc_job,
    test_qc_rule,
)

VoiceQcRouter = make_contract_router(
    prefix="/voice", tags=["契约 /v1 语音质检（qc01 / qc02 / qc06）"]
)

#: qc02 未知任务的固定业务响应体（HTTP 仍为 200，走契约业务码而非错误体）
_QC_JOB_NOT_FOUND_BODY: dict[str, Any] = {"code": 40401, "message": "任务不存在", "data": None}


def _extract_job_id(payload: Any) -> str | None:
    """批量接口顶层没有 job_id：幂等键取首个任务的 job_id；jobs 缺失/为空返回 None。"""
    if not isinstance(payload, dict):
        return None
    jobs = payload.get("jobs")
    if isinstance(jobs, list) and jobs and isinstance(jobs[0], dict):
        value = jobs[0].get("job_id")
        return str(value) if value not in (None, "") else None
    value = payload.get("job_id")
    return str(value) if value not in (None, "") else None


# job 域的幂等依赖在这里特化：批量接口用首任务 job_id 作幂等键，摘要剔除录音地址，并带任务行存活校验
qc_idempotent_job = idempotent_guard(
    SCOPE_JOB,
    verify_existing=qc_job_exists,
    extract_id=_extract_job_id,
    digest_payload=qc_idempotency_payload,
)

_RULE_TEST_DERIVED_KEY_PREFIX = "qc-rule-test:"


def _extract_rule_test_id(payload: Any) -> str:
    """qc06 幂等键：正文带 request_id 用显式键；否则由规范化正文摘要派生（v3 契约无 request_id）。"""
    if isinstance(payload, dict):
        value = payload.get("request_id")
        if value not in (None, ""):
            return str(value)
    digest = canonical_json_sha256(qc_rule_test_idempotency_payload(payload))
    return f"{_RULE_TEST_DERIVED_KEY_PREFIX}{digest}"


# request 域的幂等依赖在这里特化：qc06 契约无 request_id，缺省用正文摘要派生确定性键；摘要剔除录音地址
qc_rule_test_idempotent = idempotent_guard(
    SCOPE_REQUEST,
    extract_id=_extract_rule_test_id,
    digest_payload=qc_rule_test_idempotency_payload,
)


@VoiceQcRouter.post(
    "/qc/jobs:batch",
    status_code=status.HTTP_200_OK,
    summary="qc01 批量提交语音质检任务",
    response_model=QcBatchReceipt,
)
async def submit_qc_batch(
    request: Request,
    background: BackgroundTasks,
    reservation: Annotated[Reservation, Depends(qc_idempotent_job)],
    payload: QcBatchRequest,
) -> QcBatchReceipt | JSONResponse:
    """qc01 批量提交：幂等回放直接返回首次回执；受理成功后挂后置后台流水线。"""
    replayed = replay_response(reservation)
    if replayed is not None:
        return replayed
    receipt, pending = await accept_qc_batch(payload)
    for job_id in pending:
        background.add_task(run_qc_job, job_id)
    await record_receipt(request, reservation, status_code=status.HTTP_200_OK, body=receipt)
    return receipt


@VoiceQcRouter.post(
    "/qc/rules:test",
    status_code=status.HTTP_200_OK,
    summary="qc06 单规则同步试跑",
    response_model=QcRuleTestResponse,
    response_model_exclude_none=True,
)
async def test_qc_rule_endpoint(
    request: Request,
    reservation: Annotated[Reservation, Depends(qc_rule_test_idempotent)],
    payload: QcRuleTestRequest,
) -> QcRuleTestResponse | JSONResponse:
    """qc06 单规则同步试跑：同步返回四态结果，request 域幂等，不落任何 voice 表。"""
    replayed = replay_response(reservation)
    if replayed is not None:
        return replayed
    data = await test_qc_rule(payload)
    receipt = QcRuleTestReceipt(
        code=200,
        message="success",
        data=data.model_dump(mode="json", exclude_none=True),
    )
    await record_receipt(request, reservation, status_code=status.HTTP_200_OK, body=receipt)
    return QcRuleTestResponse(data=data)


@VoiceQcRouter.get(
    "/qc/jobs/{job_id}",
    summary="qc02 查询语音质检任务状态",
    response_model=QcJobStatusResponse,
    response_model_exclude_none=True,
)
async def get_qc_job_status(job_id: str, request: Request) -> QcJobStatusResponse | JSONResponse:
    """qc02 状态查询：未知任务回业务码 40401；可选 query event_id/request_id 走 event 域幂等。"""
    query = dict(request.query_params)
    biz_id = extract_biz_id(SCOPE_EVENT, query)
    reservation: Reservation | None = None
    if biz_id:
        digest = canonical_json_sha256(
            {"method": request.method, "path": request.url.path, "query": query}
        )
        reservation = await reserve(scope=SCOPE_EVENT, biz_id=biz_id, body_hash=digest)
        if reservation.is_replay:
            replayed = replay_response(reservation)
            if replayed is not None:
                return replayed
    try:
        data = await query_qc_job_status(job_id)
        if data is None:
            if reservation is not None:
                await record_receipt(
                    request,
                    reservation,
                    status_code=status.HTTP_200_OK,
                    body=QcNotFoundResponse(),
                )
            return JSONResponse(status_code=status.HTTP_200_OK, content=dict(_QC_JOB_NOT_FOUND_BODY))
        if reservation is not None:
            await record_receipt(
                request,
                reservation,
                status_code=status.HTTP_200_OK,
                body=QcJobStatusReceipt(
                    code=200,
                    message="success",
                    data=data.model_dump(mode="json", exclude_none=True),
                ),
            )
        return QcJobStatusResponse(data=data)
    except BaseException:
        if reservation is not None:
            await release(
                scope=reservation.scope,
                biz_id=reservation.biz_id,
                body_hash=reservation.body_hash,
            )
        raise
