"""`/v1` 语音质检接口（qc01）：controller 只做参数接收、调 service、包响应。"""

from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, Request, status
from fastapi.responses import JSONResponse

from ...base.common import make_contract_router
from ...base.deps import idempotent_guard, record_receipt, replay_response
from ...base.idempotency import SCOPE_JOB, Reservation
from .schema import QcBatchReceipt, QcBatchRequest
from .service import accept_qc_batch, qc_idempotency_payload, qc_job_exists, run_qc_job

VoiceQcRouter = make_contract_router(prefix="/voice", tags=["契约 /v1 语音质检（qc01）"])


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
