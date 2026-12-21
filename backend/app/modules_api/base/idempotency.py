"""三类幂等台账（T1.3）：`job_id` / `request_id` / `event_id`，同 ID 异正文 409。

契约口径（手册 §一「幂等」、计划 §七.6、C3）：

1. **同 ID + 完全相同正文 → 幂等返回首次回执**（`state=replay`，调用方不需要重新处理）；
2. **同 ID + 不同正文 → 409 `IDEMPOTENCY_CONFLICT`**（正文变了必须换 ID，不允许悄悄覆盖）；
3. **删除类保留幂等墓碑**（`status=tombstone`、`expires_at=NULL` 永不清理），
   否则「删除 → 重发同一 request_id」会让知识复活；
4. 台账与业务同库不同事务：登记/完成都用独立会话立即提交，**业务失败必须显式 release**，
   否则一次失败会把该 ID 永久锁在 `processing`（重试全变 409）。

正文摘要用**键序无关**的规范化 JSON（``app.utils.common_util.canonical_json_sha256``）：
契约要求「同正文」，而同一份 JSON 因键序不同被判定成「不同正文」会把正常重试逼成 409。
（签名原文用**原始字节**摘要，两者口径不同，各自都对：签名防篡改，幂等判语义同一。）

摘要前剔除 ``authorization.issued_at / expires_at``（见 ``idempotency_payload``）：
这两个值是「本次调用时刻」，重试时必重新签发，计入摘要会让合法重试必然 409。

数据访问与状态机已迁入 ``app.modules.system.idempotency.service.SystemIdempotencyService``；
本文件保留契约层适配：业务 ID 提取、错误码映射、``Reservation`` 结构，以及一次写请求的
幂等生命周期 ``IdempotencyGuard``（受理 → 交给路由 → 成功登记 / 失败释放）；
``deps.py`` 的依赖生成器只负责把生命周期挂到 ``request.state`` 与依赖退出上。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue
from sqlalchemy.exc import SQLAlchemyError

from app.core.logger import logger
from app.modules.system.idempotency.service import (
    STATE_BODY_CONFLICT,
    STATE_PROCESSING,
    STATE_REPLAY,
    SystemIdempotencyService,
)
from app.utils.common_util import canonical_json_sha256

from .errors import IDEMPOTENCY_CONFLICT, INTERNAL_ERROR, INVALID_REQUEST, ContractApiError

SCOPE_JOB = "job"
SCOPE_REQUEST = "request"
SCOPE_EVENT = "event"
IDEMPOTENCY_SCOPES: tuple[str, ...] = (SCOPE_JOB, SCOPE_REQUEST, SCOPE_EVENT)

# 每个幂等域在正文里认哪个键（契约 C3：job_id / event_id / request_id）
SCOPE_ID_KEYS: dict[str, str] = {SCOPE_JOB: "job_id", SCOPE_REQUEST: "request_id", SCOPE_EVENT: "event_id"}

_SERVICE = SystemIdempotencyService()


@dataclass(frozen=True)
class Reservation:
    """一次幂等预约的结果：`new` 表示本次是首次处理，`replay` 要直接回放 `result`。"""

    scope: str
    biz_id: str
    body_hash: str
    state: str
    result: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.state == STATE_REPLAY


def extract_biz_id(scope: str, payload: Any) -> str | None:
    """按幂等域从正文取业务 ID；`event` 域允许退化为 `request_id`（变更事件常只有请求 ID）。"""
    if not isinstance(payload, dict):
        return None
    key = SCOPE_ID_KEYS.get(scope, "request_id")
    value = payload.get(key)
    if value in (None, "") and scope == SCOPE_EVENT:
        value = payload.get("request_id")
    return str(value) if value not in (None, "") else None


#: 授权块里的「调用时刻」字段：重试必然重新签发，不计入幂等正文摘要
_IDEMPOTENCY_VOLATILE_AUTH_FIELDS = ("issued_at", "expires_at")


def idempotency_payload(payload: JsonValue) -> JsonValue:
    """幂等摘要用的正文：剔除 ``authorization`` 的时效字段。

    ``issued_at`` / ``expires_at`` 是「本次调用时刻」的映射：GSI 重试时必须重新签发
    （旧块 120 秒后过期，服务端会拒），所以同一业务请求两次调用的这两个值必不相同。
    把它们算进摘要，会让合法重试被判成「同 ID 异正文」→ 409，幂等台账在它唯一想
    解决的场景（首次成功但响应丢失后的重发）里失效。

    ``scope_id`` 保留在摘要里：不同授权范围仍视为不同正文。非 dict 正文原样返回。

    Args:
        payload: 已解析的请求正文，可能是任意 JSON 形状。

    Returns:
        JsonValue: 去掉授权块时效字段后的浅拷贝；非 dict 正文原样返回。
    """
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    auth = out.get("authorization")
    if isinstance(auth, dict):
        out["authorization"] = {
            key: value for key, value in auth.items() if key not in _IDEMPOTENCY_VOLATILE_AUTH_FIELDS
        }
    return out


def _raise_conflict(
    scope: str,
    biz_id: str,
    message: str | None = None,
    *,
    retryable: bool = False,
    code: str = IDEMPOTENCY_CONFLICT,
) -> None:
    """冲突拒绝：同 ID 异正文 / 原请求仍在处理中。`request_id` 由调用方按域补。"""
    raise ContractApiError(
        code,
        message or f"相同 {SCOPE_ID_KEYS.get(scope, 'request_id')}={biz_id} 已用于不同的请求正文。",
        retryable=retryable,
    )


async def reserve(
    *,
    scope: str,
    biz_id: str,
    body_hash: str,
    ttl_days: int | None = None,
    conflict_code: str | None = None,
    conflict_message: str | None = None,
    processing_message: str | None = None,
    store_unavailable_code: str | None = None,
) -> Reservation:
    """预约幂等键：首用返回 `new`，命中已完成记录返回 `replay`，异正文/处理中直接拒绝。

    Args:
        scope: 幂等域标识。
        biz_id: 幂等业务 ID。
        body_hash: 正文摘要，用于判定同 ID 是否同正文。
        ttl_days: 预约有效期天数；不传沿用 `CONTRACT_IDEMPOTENCY_TTL_DAYS`。
        conflict_code: 异正文 / 处理中时落的契约码；不传沿用 `IDEMPOTENCY_CONFLICT`（409）。
        conflict_message: 异正文时的文案；不传沿用默认文案。
        processing_message: 原请求仍在处理中时的文案；不传沿用默认文案。
        store_unavailable_code: 幂等台账不可用时落的契约码；不传沿用 `INTERNAL_ERROR`（500）。

    Returns:
        Reservation: 预约结果；命中已完成记录时带首次回执 `result`。
    """
    try:
        outcome = await _SERVICE.reserve(scope=scope, biz_id=biz_id, body_hash=body_hash, ttl_days=ttl_days)
    except SQLAlchemyError as exc:
        raise ContractApiError(
            store_unavailable_code or INTERNAL_ERROR, "幂等台账暂不可用，请稍后重试。", retryable=True
        ) from exc

    if outcome.state == STATE_BODY_CONFLICT:
        _raise_conflict(scope, biz_id, conflict_message, code=conflict_code or IDEMPOTENCY_CONFLICT)
    if outcome.state == STATE_PROCESSING:
        if conflict_code is None:
            _raise_conflict(scope, biz_id, "原请求仍在处理中，请稍后使用同一正文重试。", retryable=True)
        _raise_conflict(
            scope,
            biz_id,
            processing_message or "原请求仍在处理中，请稍后使用同一正文重试。",
            code=conflict_code,
        )
    return Reservation(
        scope=scope,
        biz_id=biz_id,
        body_hash=body_hash,
        state=outcome.state,
        result=outcome.result,
    )


async def lookup_result(
    *, scope: str, biz_id: str, store_unavailable_code: str | None = None
) -> dict[str, Any] | None:
    """读取已完成幂等台账的首次结果；记录不存在或仍在处理中返回 None。

    Args:
        scope: 幂等域标识。
        biz_id: 幂等业务 ID。
        store_unavailable_code: 幂等台账不可用时落的契约码；不传沿用 `INTERNAL_ERROR`（500）。

    Returns:
        dict[str, Any] | None: 首次回执投影；不存在或尚未完成返回 None。
    """
    try:
        return await _SERVICE.get_result(scope=scope, biz_id=biz_id)
    except SQLAlchemyError as exc:
        raise ContractApiError(
            store_unavailable_code or INTERNAL_ERROR, "幂等台账暂不可用，请稍后重试。", retryable=True
        ) from exc


async def complete(
    *,
    scope: str,
    biz_id: str,
    body_hash: str,
    result: dict[str, Any] | None = None,
    tombstone: bool = False,
    ttl_days: int | None = None,
) -> None:
    """登记首次结果：`tombstone=true` 用于删除类（`expires_at=NULL`，永不清理）。

    Args:
        scope: 幂等域标识。
        biz_id: 幂等业务 ID。
        body_hash: 正文摘要。
        result: 首次回执（状态码与响应体）。
        tombstone: 删除类传 True，回执永不清理。
        ttl_days: 回执保留天数；不传沿用 `CONTRACT_IDEMPOTENCY_TTL_DAYS`。
    """
    await _SERVICE.complete(
        scope=scope,
        biz_id=biz_id,
        body_hash=body_hash,
        result=result,
        tombstone=tombstone,
        ttl_days=ttl_days,
    )


async def release(*, scope: str, biz_id: str, body_hash: str) -> None:
    """失败回滚：删掉预约，让同一 ID 的后续重试能重新进入处理（墓碑记录不受影响）。"""
    await _SERVICE.release(scope=scope, biz_id=biz_id, body_hash=body_hash)


async def purge_expired(*, current_ms: int | None = None) -> int:
    """物理清理过期台账（墓碑 `expires_at IS NULL` 不清），返回清理条数。"""
    return await _SERVICE.purge_expired(current_ms=current_ms)


# 业务对象存活校验：入参是幂等业务 ID，返回它对应的业务行是否还在
VerifyExisting = Callable[[str], Awaitable[bool]]


async def reserve_with_verify(
    *,
    scope: str,
    biz_id: str,
    digest: str,
    verify_existing: VerifyExisting | None,
    store_unavailable_code: str | None = None,
) -> Reservation:
    """预约幂等键；回放前先确认业务行还在，否则作废台账按首次请求重跑。

    Args:
        scope: 幂等域标识。
        biz_id: 幂等业务 ID。
        digest: 正文摘要，用于判定「同 ID 是否同正文」。
        verify_existing: 可选的业务存活校验；不传时命中台账直接回放。
        store_unavailable_code: 幂等台账不可用时落的契约码；不传沿用 `INTERNAL_ERROR`。

    Returns:
        Reservation: 本次预约；校验不通过时为作废重约后的新预约。
    """
    reservation = await reserve(
        scope=scope, biz_id=biz_id, body_hash=digest, store_unavailable_code=store_unavailable_code
    )
    if reservation.is_replay and verify_existing is not None and not await verify_existing(biz_id):
        # 台账在、业务行没了：不回放，否则回执与业务永远脉络不对（#02 会一直 404）
        logger.warning("幂等回放目标已不存在，作废台账重新受理: scope={} biz_id={}", scope, biz_id)
        await release(scope=scope, biz_id=biz_id, body_hash=digest)
        reservation = await reserve(
            scope=scope, biz_id=biz_id, body_hash=digest, store_unavailable_code=store_unavailable_code
        )
    return reservation


@dataclass(frozen=True)
class GuardEntry:
    """一次幂等受理记录：``enter`` 产生，收尾时按它释放或登记。"""

    biz_id: str
    digest: str
    reservation: Reservation


class IdempotencyGuard:
    """写请求的幂等生命周期：受理（抽取键、算摘要、预约）→ 收尾（登记或释放）。"""

    def __init__(
        self,
        scope: str,
        *,
        verify_existing: VerifyExisting | None = None,
        extract_id: Callable[[Any], str | None] | None = None,
        digest_payload: Callable[[JsonValue], JsonValue] | None = None,
        store_unavailable_code: str | None = None,
    ) -> None:
        self._scope = scope
        self._verify_existing = verify_existing
        self._extract_id = extract_id
        self._digest_payload = idempotency_payload if digest_payload is None else digest_payload
        self._store_unavailable_code = store_unavailable_code

    async def enter(self, payload: JsonValue) -> GuardEntry:
        """受理一次写请求：抽取幂等键、算摘要并预约幂等键。

        Args:
            payload: 已解析的请求正文，用于取幂等键与算摘要。

        Returns:
            GuardEntry: 本次预约结果及收尾要用的键、摘要；缺幂等键抛 400。
        """
        biz_id = self._extract_id(payload) if self._extract_id is not None else extract_biz_id(self._scope, payload)
        if not biz_id:
            raise ContractApiError(
                INVALID_REQUEST,
                f"缺少幂等键 {SCOPE_ID_KEYS[self._scope]}，写操作必须携带。",
            )
        digest = canonical_json_sha256(self._digest_payload(payload))
        reservation = await reserve_with_verify(
            scope=self._scope,
            biz_id=biz_id,
            digest=digest,
            verify_existing=self._verify_existing,
            store_unavailable_code=self._store_unavailable_code,
        )
        return GuardEntry(biz_id=biz_id, digest=digest, reservation=reservation)

    async def abandon(self, entry: GuardEntry) -> None:
        """异常路径释放预约，让同一 ID 的后续重试能重新进入处理。

        Args:
            entry: ``enter`` 返回的受理记录。
        """
        await release(scope=self._scope, biz_id=entry.biz_id, body_hash=entry.digest)

    async def settle(
        self,
        entry: GuardEntry,
        *,
        result: dict[str, Any] | None,
        failed: bool,
        tombstone: bool = False,
    ) -> None:
        """正常退出时收尾：成功登记回执，失败或没有结果则释放预约。

        Args:
            entry: ``enter`` 返回的受理记录。
            result: 首次回执（状态码与响应体）；为 None 视为没有可登记的结果。
            failed: 本次请求是否以失败响应结束。
            tombstone: 删除类传 True，回执永不清理。
        """
        if failed or result is None:
            await release(scope=self._scope, biz_id=entry.biz_id, body_hash=entry.digest)
            return
        await complete(
            scope=self._scope,
            biz_id=entry.biz_id,
            body_hash=entry.digest,
            result=result,
            tombstone=tombstone,
        )
