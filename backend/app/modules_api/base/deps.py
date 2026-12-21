"""`/v1` 依赖接线：验签流程在 ``signature.verify_request``，幂等生命周期在
``idempotency.IdempotencyGuard``，本文件只把二者挂到 FastAPI 上。

为什么验签要放在依赖里、而不是在函数体第一行：
1. 签名原文最后一行是**原始正文**的 SHA-256，任何「先解析再序列化」都会改变字节
   （键顺序、空格、中文转义），所以必须在 Pydantic 之前拿到 `request.body()`；
2. 路由级 `dependencies=[Depends(verified_signature)]` 保证未通过验签的请求连 400 参数校验
   都不会触发 —— 契约里签名失败只回 401 `UNAUTHORIZED`，不泄露字段级信息；
3. 五个签名头在这里声明成 Header 参数，**只为让 Swagger/OpenAPI 显示「必须带哪几个头」**；
   真实性校验仍由 `verify_request` 做。它们一律声明为**可选**：一旦声明成必填，
   FastAPI 会先抛参数校验错误（400 `INVALID_REQUEST`），把契约规定的 401 改掉。

留痕顺序（T1.4）：验签每完成一步就通过回调把已知信息写进 `request.state`，**失败点之前的
进度不会丢**；被拒请求由路由类的审计内层照常落 `sbp_ai_system_api_log`，`security_check`
里能看出是缺头、时钟越窗、签名不符还是 nonce 重放。
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Annotated, Any

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, JsonValue

from app.config.setting import settings
from app.core.logger import logger
from app.core.request_body import get_json_body
from app.core.router_class import set_audit_security, set_audit_username
from app.core.security_signature import (
    HEADER_CLIENT_ID,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_VERSION,
    SIGNATURE_VERSION,
    signature_rule_doc,
)

from .audit import AUTH_MODE_HMAC
from .idempotency import (
    SCOPE_EVENT,
    SCOPE_JOB,
    SCOPE_REQUEST,
    IdempotencyGuard,
    Reservation,
    VerifyExisting,
    complete,
    idempotency_payload,
    purge_expired as purge_idempotency,
)
from .nonce import nonce_store
from .signature import SecurityTrace, SignatureMaterial, verify_authorization, verify_request

def make_verified_signature(
    *,
    unavailable_code: str | None = None,
    unavailable_message: str | None = None,
    unauthorized_code: str | None = None,
    log_body_on_failure: bool = True,
) -> Callable[..., Awaitable[SignatureMaterial]]:
    """生成契约验签依赖：可传特化的不可用码/未授权码/文案与关闭 DEBUG 正文打印（默认沿用现行为）。

    Args:
        unavailable_code: 缺密钥或 nonce 台账不可用时落的契约码；不传沿用 ``AUTHORIZATION_UNAVAILABLE``。
        unavailable_message: 与 ``unavailable_code`` 配套的文案；不传时内置码取默认话术。
        unauthorized_code: 验签失败或 nonce 重放时落的契约码；不传沿用 ``UNAUTHORIZED``。
        log_body_on_failure: 验签失败时 DEBUG 是否打印请求体原文；默认 True（既有行为），CTI 传 False。

    Returns:
        Callable[..., Awaitable[SignatureMaterial]]: 可直接交给 ``Depends()`` 的验签依赖。
    """
    # 签名原文口径写在 `X-AI-Signature` 的说明里：Swagger 上看不到模块 docstring，
    # 而签名最常被问的就是「这个 hex 怎么算」。文字本身与 POC 共用一份（`security_signature`），
    # 失败码随特化参数同步，默认仍为 `UNAUTHORIZED`。
    signature_rule = signature_rule_doc(unauthorized_code=unauthorized_code or "UNAUTHORIZED")

    async def dependency(
        request: Request,
        _version: Annotated[
            str | None,
            Header(
                alias=HEADER_VERSION,
                description=f"签名版本，当前固定 `{SIGNATURE_VERSION}`。",
                examples=[SIGNATURE_VERSION],
            ),
        ] = None,
        _client_id: Annotated[
            str | None,
            Header(
                alias=HEADER_CLIENT_ID,
                description="调用方标识，双方接入时约定；本期为 `gsi-service`。",
                examples=[settings.CONTRACT_V1_CLIENT_ID],
            ),
        ] = None,
        _timestamp: Annotated[
            str | None,
            Header(
                alias=HEADER_TIMESTAMP,
                description="13 位 Unix 毫秒时间戳；与服务端时钟偏差不得超过 ±5 分钟。",
                examples=["1793258848000"],
            ),
        ] = None,
        _nonce: Annotated[
            str | None,
            Header(
                alias=HEADER_NONCE,
                description="16–128 位 `[A-Za-z0-9_-]` 随机串，窗口内不可重复；重复视为重放。",
                examples=["5f1c9b2e7a4d4c2e"],
            ),
        ] = None,
        _signature: Annotated[
            str | None,
            Header(
                alias=HEADER_SIGNATURE,
                description=signature_rule,
                examples=["9d1c0f4a7b2e6c8d5a3f1e9b7c4d2a0f8e6c4b2a1d9f7e5c3b1a9f7e5c3b1a9f"],
            ),
        ] = None,
    ) -> SignatureMaterial:
        """校验五头签名与 nonce 防重放，返回验签材料（审计存摘要，不存原文与密钥）。

        上面的 Header 参数只用于 OpenAPI 展示，函数体统一从 `request.headers` 读原始值，
        避免「声明为可选」把缺失头的场景放过。验签流程本身在 ``signature.verify_request``，
        这里只把请求上的原始字节、正文与审计留痕回调接上去。

        Args:
            request: 当前请求，提供原始字节、正文与请求头。
            _version: 只用于 OpenAPI 展示签名版本头，不参与判定。
            _client_id: 只用于 OpenAPI 展示调用方标识头，不参与判定。
            _timestamp: 只用于 OpenAPI 展示时间戳头，不参与判定。
            _nonce: 只用于 OpenAPI 展示随机串头，不参与判定。
            _signature: 只用于 OpenAPI 展示签名头及其计算口径说明，不参与判定。

        Returns:
            SignatureMaterial: 验签通过的客户端标识与签名摘要；失败抛 ``ContractApiError``。
        """
        # 签名原文最后一行是正文的 SHA-256，必须拿原始字节；body() 自带字节缓存，
        # 与下面的 get_json_body（解析结果缓存）共用同一次读取
        body = await request.body()
        payload = await get_json_body(request)

        def flush(trace: SecurityTrace) -> None:
            """把当前已知的鉴权上下文写入 request.state（审计在响应后异步取用）。"""
            set_audit_security(
                request,
                auth_mode=AUTH_MODE_HMAC,
                client_id=trace.client_id,
                request_id=trace.request_id,
                security_check=trace.record.as_dict(),
            )

        verified = await verify_request(
            request.headers,
            method=request.method,
            path=request.url.path,
            query=request.url.query or "",
            body=body,
            payload=payload,
            flush=flush,
            check_nonce=nonce_store.register,
            unauthorized_code=unauthorized_code,
            unavailable_code=unavailable_code,
            unavailable_message=unavailable_message,
            log_body_on_failure=log_body_on_failure,
        )
        # 操作人：能拿到 user_id 就记用户，否则记调用方（/api/v1 侧是登录名，两套口径同一列）
        set_audit_username(
            request,
            f"user:{verified.user_id}" if verified.user_id else f"client:{verified.material.client_id}",
        )
        return verified.material

    return dependency


# 默认验签依赖：既有路由直接复用，行为与特化前一致
verified_signature = make_verified_signature()


async def enforced_authorization(request: Request) -> None:
    """校验正文里到达的 `authorization` / `scope` 块：跨度 ≤120s、且未过期（T1.1）。

    骨架期用「到达即校验」而不是「必填校验」：字段必填性随各 Tx 按手册逐字段落地，
    这里先把最容易被误用的时效口径钉住（POC 疑点 Q1/Q2）。
    """
    payload = await get_json_body(request)
    if not isinstance(payload, dict):
        return
    verify_authorization(payload.get("authorization") or payload.get("scope"))


def idempotent_guard(
    scope: str,
    *,
    verify_existing: VerifyExisting | None = None,
    extract_id: Callable[[Any], str | None] | None = None,
    digest_payload: Callable[[JsonValue], JsonValue] | None = None,
    store_unavailable_code: str | None = None,
) -> Callable[[Request], AsyncGenerator[Reservation, None]]:
    """按幂等域生成依赖：预约 → 交给路由 → 成功登记结果 / 失败释放。

    ``verify_existing`` 是可选的业务存活校验：台账保留 90 天，而业务行可能被清库/迁库
    带走——不校验就会一直回放首次回执（而对应的 #02 永远 404）。校验不通过时作废该条台账，
    按首次请求重新受理。

    失败有**两条出口**，都必须释放预约，否则该 ID 会被锁在 `processing`（重试全部 409）：

    1. **正常退出**：契约路由类把异常换成了错误响应（异常不再上抛），依赖栈看到的是
       "正常返回"——FastAPI 的依赖收尾在响应发出之后才执行，try/except 根本收不到，
       所以失败判定用 `request.state.contract_failed` 标记（见 else 分支）；
    2. **异常被抛进生成器**：客户端断连（GeneratorExit）、请求任务被取消（CancelledError）、
       或路由类没接住的异常（如响应序列化失败）——此时 yield 之后的代码不会执行，
       只有 except 分支能释放（见 except 分支）。

    Args:
        scope: 幂等域标识，决定从正文哪个字段取幂等键。
        verify_existing: 可选的回放前存活校验；返回 False 时作废台账、按首次请求重新受理。
        extract_id: 可选的自定义幂等键抽取器（批量接口的幂等键不在顶层）；不传时按 scope 从固定的 job_id / request_id / event_id 字段取。
        digest_payload: 可选的摘要前正文变换；不传时用 ``idempotency_payload`` 剔除通用时效字段，传了则由它完全接管归一化。
        store_unavailable_code: 幂等台账不可用时落的契约码；不传沿用 ``INTERNAL_ERROR``。

    Returns:
        Callable[[Request], AsyncGenerator[Reservation, None]]: 可直接交给 ``Depends()`` 的依赖。
    """

    guard = IdempotencyGuard(
        scope,
        verify_existing=verify_existing,
        extract_id=extract_id,
        digest_payload=idempotency_payload if digest_payload is None else digest_payload,
        store_unavailable_code=store_unavailable_code,
    )

    async def dependency(request: Request) -> AsyncGenerator[Reservation, None]:
        payload = await get_json_body(request)
        entry = await guard.enter(payload)
        request.state.idempotency_reservation = entry.reservation

        if entry.reservation.is_replay:
            # 回放请求没有占用新预约，不能释放首次记录
            yield entry.reservation
            return

        try:
            yield entry.reservation
        except BaseException:
            # 出口 2：异常抛进生成器。用 shield 让释放动作在取消场景下仍能于后台完成；
            # CancelledError/GeneratorExit 单独处理（它们不是 Exception），原异常继续上抛。
            try:
                await asyncio.shield(guard.abandon(entry))
            except asyncio.CancelledError:
                logger.warning("请求取消中，幂等预约释放转入后台执行: scope={} biz_id={}", scope, entry.biz_id)
            except Exception as exc:
                logger.error(
                    "幂等预约异常路径释放失败（该 ID 将锁在 processing 直到 TTL 过期）: scope={} biz_id={} err={}",
                    scope,
                    entry.biz_id,
                    exc,
                )
            raise
        else:
            # 出口 1：正常退出（契约路由已把异常换成错误响应）。
            if getattr(request.state, "idempotency_settled", False):
                # 已提前登记（见 record_receipt），依赖退出只做兜底，不再重复写
                return
            await guard.settle(
                entry,
                result=getattr(request.state, "idempotency_result", None),
                failed=bool(getattr(request.state, "contract_failed", False)),
                tombstone=bool(getattr(request.state, "idempotency_tombstone", False)),
            )

    return dependency


async def record_receipt(
    request: Request,
    reservation: Reservation,
    *,
    status_code: int,
    body: BaseModel,
    tombstone: bool = False,
    extra: dict[str, Any] | None = None,
) -> None:
    """登记幂等回执并**立即提交**：路由成功时必须调用。

    依赖的收尾代码在响应发出后才执行，调用方收到 202 立刻重试时预约还停在 processing，
    会被误判成「原请求仍在处理中」而回 409。提前提交后，依赖退出只做兜底，不再重复登记。

    ``body`` 直接收响应模型、序列化在这里做：回执与首次响应用同一份形状定义，
    调用方不必各自 ``model_dump``，也就不会出现「回放与首次字段不一致」。
    ``tombstone=True`` 用于删除类（`expires_at=NULL` 永不清理），防止「删除后重发同一
    request_id」把已删内容复活。

    Args:
        request: 当前请求，用于把回执挂到 ``request.state`` 供依赖兜底。
        reservation: 本次幂等预约；回放请求不重复登记。
        status_code: 首次响应的状态码，回放时原样发回。
        body: 已构造好的响应模型。
        tombstone: 删除类传 `True`，台账永不清理。
        extra: 可选的额外回执元信息（合入 `result_ref`）；默认不附加，保持既有回执形状不变。

    Returns:
        None: 回执已立即提交。
    """
    if reservation.is_replay:
        return
    result = {"status_code": int(status_code), "body": body.model_dump(mode="json")}
    if extra:
        result.update(extra)
    await complete(
        scope=reservation.scope,
        biz_id=reservation.biz_id,
        body_hash=reservation.body_hash,
        result=result,
        tombstone=tombstone,
    )
    request.state.idempotency_result = result
    request.state.idempotency_settled = True


def replay_response(reservation: Reservation) -> JSONResponse | None:
    """幂等回放：同 ID 同正文的重试直接回首次结果（状态码随结果一起存），不重复执行。"""
    if not reservation.is_replay:
        return None
    payload = reservation.result or {}
    return JSONResponse(
        status_code=int(payload.get("status_code", 200)),
        content=payload.get("body", {}),
        headers={"X-Idempotent-Replay": "true"},
    )


# 三类幂等域各一个依赖实例（scope 在生成时固定，路由用哪个域一目了然）
idempotent_job = idempotent_guard(SCOPE_JOB)
idempotent_request = idempotent_guard(SCOPE_REQUEST)
idempotent_event = idempotent_guard(SCOPE_EVENT)


async def contract_store_ready() -> None:
    """启动自检：清理过期 nonce 与过期幂等台账；失败只记日志，不阻断启动。"""
    removed_nonce = await nonce_store.purge_expired()
    removed_idem = await purge_idempotency()
    if removed_nonce or removed_idem:
        logger.info("==== 契约台账清理：过期 nonce {} 条、过期幂等 {} 条 ====", removed_nonce, removed_idem)
