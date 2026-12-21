"""正式 `/v1` 的验签 module：算法在 `app/core/security_signature.py`，这里做口径翻译与一次请求的完整验证。

契约口径（手册 §四「公共请求头与签名」）——签名原文 7 行、LF 连接、**末尾无换行**：

    v1
    {X-AI-Client-Id}
    {X-AI-Timestamp}
    {X-AI-Nonce}
    {大写 HTTP 方法}
    {原始路径及可选查询字符串}
    {请求正文原始字节的 SHA-256 小写十六进制摘要}

签名 = ``HMAC-SHA256(共享密钥, 原文)`` 的 64 位小写十六进制。

本模块与公共安全层的关系（POC 下线后仍成立）：
1. **算法同一份**：原文拼装、时间窗、nonce 格式、`authorization` 跨度都在
   `app/core/security_signature.py`，本模块不持有拷贝；
2. **口径翻译**：验签失败统一 401 `UNAUTHORIZED`，共享密钥未配置归 503
   `AUTHORIZATION_UNAVAILABLE`（失败关闭），话术不回显期望值；
3. **一次请求的验证流程**在 ``verify_request``：五头验签 → nonce 原子登记（`nonce.py`）→
   审计留痕逐步回填，不依赖 FastAPI / `Request`；留痕的落点由调用方传 ``flush`` 回调，
   `deps.py` 只负责把回调接到 `request.state`；
4. 验签必须拿**原始字节**算摘要，不能先解析 JSON 再序列化（键序、空格、中文转义都会变），
   所以验签在依赖里、在 Pydantic 之前执行。
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from app.config.setting import settings
from app.core.logger import logger
from app.core.rich_print import pretty_log
from app.core.security_signature import (
    HEADER_CLIENT_ID,
    HEADER_NONCE,
    HEADER_TIMESTAMP,
    AuthorizationCheckError,
    AuthorizationFailure,
    SignatureCheckError,
    SignatureFailure,
    VerifiedSignature,
    body_digest,
    check_authorization_window,
    check_signature,
    headers_present,
    now_ms,
    parse_signature_headers as _parse_signature_headers,
    timestamp_deviation_ms,
)

from .audit import NONCE_FIRST_USE, NONCE_REUSED, SIGNATURE_FAILED, SIGNATURE_PASSED, SecurityRecord
from .errors import (
    AUTHORIZATION_UNAVAILABLE,
    DEFAULT_MESSAGES,
    INVALID_REQUEST,
    SCOPE_REQUIRED,
    UNAUTHORIZED,
    ContractApiError,
)
from .nonce import nonce_store

__all__ = [
    "SecurityTrace",
    "SignatureMaterial",
    "VerifiedRequest",
    "body_meta",
    "parse_signature_headers",
    "verify_authorization",
    "verify_request",
    "verify_signature",
]


@dataclass(frozen=True)
class SignatureMaterial:
    """验签通过后的材料：只留客户端标识与签名摘要（审计存摘要，不存原文与密钥）。"""

    client_id: str
    nonce: str
    timestamp_ms: int
    timestamp_deviation_ms: int
    signature_digest: str
    headers_present: tuple[str, ...]


@dataclass(frozen=True)
class SecurityTrace:
    """写进审计的验签上下文：客户端标识、请求 ID 与逐步填充的校验记录。"""

    client_id: str | None
    request_id: str | None
    record: SecurityRecord


@dataclass(frozen=True)
class VerifiedRequest:
    """一次请求验签通过的结果：验签材料与审计回填依据。"""

    material: SignatureMaterial
    request_id: str | None
    user_id: str | None


def body_meta(payload: object) -> tuple[str | None, str | None]:
    """从已解析的正文取 (request_id, user_id)：用于审计回带与操作人回填，取不到不影响主流程。

    Args:
        payload: 已解析的正文，非对象形状时两项都取不到。
    """
    if not isinstance(payload, dict):
        return None, None
    request_id = payload.get("request_id")
    user_id = payload.get("user_id")
    return (
        str(request_id) if request_id not in (None, "") else None,
        str(user_id) if user_id not in (None, "") else None,
    )

def _as_contract_error(exc: SignatureCheckError, *, unauthorized_code: str | None = None) -> ContractApiError:
    """验签失败归口：密钥未配置是「服务不可用」，其余一律 401（默认 `UNAUTHORIZED`）。

    Args:
        exc: 安全层抛出的验签检查异常。
        unauthorized_code: 验签失败时落的契约码；不传沿用 ``UNAUTHORIZED``。

    Returns:
        ContractApiError: 已映射状态码与默认文案的契约异常。
    """
    if exc.reason is SignatureFailure.SECRET_NOT_CONFIGURED:
        return ContractApiError(AUTHORIZATION_UNAVAILABLE, exc.message)
    return ContractApiError(unauthorized_code or UNAUTHORIZED, exc.message)


def parse_signature_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """取五个签名头的去空白值；缺任意一个都按 401 拒绝（不是 400 参数校验）。"""
    try:
        return _parse_signature_headers(headers)
    except SignatureCheckError as exc:
        raise _as_contract_error(exc) from exc


def verify_signature(
    headers: Mapping[str, str],
    *,
    method: str,
    path: str,
    query: str,
    body: bytes,
    secret: str | None = None,
    client_id: str | None = None,
    clock_skew_ms: int | None = None,
    current_ms: int | None = None,
    unauthorized_code: str | None = None,
) -> SignatureMaterial:
    """按契约顺序验签：缺头 → 版本/客户端 → 时间窗 → nonce 格式 → 签名比对。

    **不含 nonce 防重放**：那一步要落库原子登记，见 `nonce.NonceStore.register`。
    先验签再登记，否则伪造请求可以抢占合法 nonce。

    Args:
        headers: 原始请求头。
        method: 大写 HTTP 方法，参与签名原文拼装。
        path: 原始请求路径（含契约前缀）。
        query: 未解码的查询字符串，无查询串时为空串。
        body: 原始请求体字节。
        secret: 共享密钥；不传沿用配置值。
        client_id: 认可的调用方标识；不传沿用配置值。
        clock_skew_ms: 时间戳容许窗口（毫秒）；不传沿用配置值。
        current_ms: 本次请求的判定时刻（Unix 毫秒）；不传时取当前时间。
        unauthorized_code: 验签失败时落的契约码；不传沿用 ``UNAUTHORIZED``。
    """
    try:
        verified: VerifiedSignature = check_signature(
            headers,
            method=method,
            path=path,
            query=query,
            body=body,
            secret=secret if secret is not None else settings.CONTRACT_V1_SHARED_SECRET,
            client_id=client_id if client_id is not None else settings.CONTRACT_V1_CLIENT_ID,
            clock_skew_ms=clock_skew_ms if clock_skew_ms is not None else settings.CONTRACT_CLOCK_SKEW_MS,
            current_ms=current_ms,
        )
    except SignatureCheckError as exc:
        raise _as_contract_error(exc, unauthorized_code=unauthorized_code) from exc

    return SignatureMaterial(
        client_id=verified.client_id,
        nonce=verified.nonce,
        timestamp_ms=verified.timestamp_ms,
        timestamp_deviation_ms=verified.timestamp_deviation_ms,
        # 审计只存「前 8 + 后 4」：够对账，又不足以复用签名
        signature_digest=verified.signature_hex[:8] + verified.signature_hex[-4:],
        headers_present=verified.headers_present,
    )


async def verify_request(
    headers: Mapping[str, str],
    *,
    method: str,
    path: str,
    query: str,
    body: bytes,
    payload: object,
    flush: Callable[[SecurityTrace], None],
    check_nonce: Callable[..., Awaitable[bool]] | None = None,
    current_ms: int | None = None,
    unauthorized_code: str | None = None,
    unavailable_code: str | None = None,
    unavailable_message: str | None = None,
    log_body_on_failure: bool = True,
) -> VerifiedRequest:
    """校验一次请求的五头签名、共享密钥与 nonce 防重放，逐步回填审计记录。

    留痕按失败点逐步回填：每次 ``SecurityRecord`` 变化后立即调用 ``flush``，
    被拒请求也能看出是缺头、时钟越窗、签名不符还是 nonce 重放。

    Args:
        headers: 原始请求头。
        method: 大写 HTTP 方法，参与签名原文拼装。
        path: 原始请求路径（含契约前缀）。
        query: 未解码的查询字符串，无查询串时为空串。
        body: 原始请求体字节；摘要取原始字节，不能先解析再序列化。
        payload: 已解析的正文，只用于取 request_id / user_id 回填审计。
        flush: 每次留痕变化时的回写回调，保证失败点之前的进度不丢。
        check_nonce: nonce 原子登记器；不传时用模块单例 ``nonce_store.register``。
        current_ms: 本次请求的判定时刻（Unix 毫秒）；不传时取当前时间。
        unauthorized_code: 验签失败与 nonce 重放时落的契约码；不传沿用 ``UNAUTHORIZED``。
        unavailable_code: 缺密钥或 nonce 台账不可用时落的契约码；不传沿用 ``AUTHORIZATION_UNAVAILABLE``。
        unavailable_message: 与 ``unavailable_code`` 配套的不可用文案；不传时内置码取默认文案。
        log_body_on_failure: 验签失败时 DEBUG 是否打印请求体原文；默认 True（既有行为），CTI 传 False。

    Returns:
        VerifiedRequest: 验签材料与审计回填依据；失败抛 ``ContractApiError``。
    """
    request_id, user_id = body_meta(payload)
    current = now_ms() if current_ms is None else current_ms
    record = SecurityRecord(
        headers_present=list(headers_present(headers)),
        timestamp_deviation_ms=timestamp_deviation_ms(headers, header_name=HEADER_TIMESTAMP, current_ms=current),
    )
    header_client = (headers.get(HEADER_CLIENT_ID) or "").strip() or None
    trace = SecurityTrace(client_id=header_client, request_id=request_id, record=record)

    flush(trace)

    if not settings.CONTRACT_V1_SHARED_SECRET.strip():
        # 缺密钥时绝不能放行：放行等于把 HMAC 鉴权关掉，且不会有任何异常提示
        code = unavailable_code or AUTHORIZATION_UNAVAILABLE
        message = _unavailable_message(
            AUTHORIZATION_UNAVAILABLE, code, unavailable_message, "服务端未配置 HMAC 共享密钥，暂不可用。"
        )
        record.failure_code = code
        flush(trace)
        raise ContractApiError(code, message)

    try:
        material = verify_signature(
            headers,
            method=method,
            path=path,
            query=query,
            body=body,
            current_ms=current,
            unauthorized_code=unauthorized_code,
        )
    except ContractApiError as exc:
        record.signature_result = SIGNATURE_FAILED
        record.failure_code = exc.code
        flush(trace)
        if settings.DEBUG:
            # 联调取证：签名对不上只能靠「原始字节」定位——客户端拿同一摘要自查发的是不是同一份数据
            # （多行 JSON 被工具重排、末尾换行、BOM 都会变摘要）。只打摘要与长度，不落密钥与正文。
            logger.warning(
                "验签失败 {}：path={} query='{}' body_len={} body_sha256={} timestamp={} nonce={} deviation_ms={}",
                exc.code,
                path,
                query,
                len(body),
                body_digest(body),
                headers.get(HEADER_TIMESTAMP),
                headers.get(HEADER_NONCE),
                record.timestamp_deviation_ms,
            )
            if log_body_on_failure:
                logger.warning(f"请求体原文: \n{pretty_log(body)}")
        raise

    record.signature_result = SIGNATURE_PASSED
    record.signature_digest = material.signature_digest
    record.timestamp_deviation_ms = material.timestamp_deviation_ms
    flush(trace)

    register = nonce_store.register if check_nonce is None else check_nonce
    try:
        first_use = await register(
            client_id=material.client_id,
            nonce=material.nonce,
            request_id=request_id,
            current_ms=current,
        )
    except ContractApiError as exc:
        if unavailable_code and exc.code == AUTHORIZATION_UNAVAILABLE:
            message = _unavailable_message(
                AUTHORIZATION_UNAVAILABLE, unavailable_code, unavailable_message, exc.message
            )
            record.failure_code = unavailable_code
            flush(trace)
            raise ContractApiError(unavailable_code, message, request_id=exc.request_id) from exc
        record.failure_code = exc.code
        flush(trace)
        raise

    if not first_use:
        replay_code = unauthorized_code or UNAUTHORIZED
        record.nonce_state = NONCE_REUSED
        record.failure_code = replay_code
        flush(trace)
        raise ContractApiError(replay_code, "nonce 已使用（疑似重放请求），请重新生成。", request_id=request_id)

    record.nonce_state = NONCE_FIRST_USE
    flush(trace)
    return VerifiedRequest(material=material, request_id=request_id, user_id=user_id)


def _unavailable_message(original_code: str, code: str, explicit: str | None, default: str) -> str:
    """不可用文案：显式传入优先；特化到其它内置码取默认话术；否则沿用场景原文。"""
    if explicit is not None:
        return explicit
    if code != original_code and code in DEFAULT_MESSAGES:
        return DEFAULT_MESSAGES[code]
    return default


def verify_authorization(
    authorization: Mapping[str, object] | None,
    *,
    current_ms: int | None = None,
    max_ttl_ms: int | None = None,
) -> None:
    """校验正文里的 `authorization {scope_id, issued_at, expires_at}`。

    契约只写「最长 120 秒，过期拒绝」，没给专用错误码（POC 疑点 Q1/Q2）：
    - 缺块 → 400 `SCOPE_REQUIRED`（手册 §八 明示该码表示缺少范围）；
    - 跨度超限 / 字段非法 → 400 `INVALID_REQUEST`（错在请求本身，重试无意义）；
    - 已过期 → 401 `UNAUTHORIZED`（凭据失效语义，要求 GSI 重签）。
    `authorization` 是可选块的接口（如 #08 创建会话）传 None 时直接跳过。
    判定本身在 `app/core/security_signature.check_authorization_window`，这里只做形态检查与归口。
    """
    if authorization is None:
        return
    if not isinstance(authorization, Mapping):
        raise ContractApiError(INVALID_REQUEST, "authorization 必须是对象。")

    issued_at = authorization.get("issued_at")
    expires_at = authorization.get("expires_at")
    if not isinstance(issued_at, int) or not isinstance(expires_at, int):
        raise ContractApiError(INVALID_REQUEST, "authorization.issued_at / expires_at 须为 Unix 毫秒整数。")

    ttl_limit = max_ttl_ms if max_ttl_ms is not None else settings.CONTRACT_AUTHORIZATION_MAX_TTL_MS
    try:
        check_authorization_window(
            scope_id=str(authorization.get("scope_id") or ""),
            issued_at=issued_at,
            expires_at=expires_at,
            current_ms=current_ms,
            max_ttl_ms=ttl_limit,
        )
    except AuthorizationCheckError as exc:
        raise _as_contract_authorization_error(exc) from exc


def _as_contract_authorization_error(exc: AuthorizationCheckError) -> ContractApiError:
    """`authorization` 失败归口：缺范围 400 `SCOPE_REQUIRED`，已过期 401，其余 400。"""
    if exc.reason is AuthorizationFailure.SCOPE_MISSING:
        return ContractApiError(SCOPE_REQUIRED, "缺少 authorization.scope_id。")
    if exc.reason is AuthorizationFailure.EXPIRED:
        return ContractApiError(UNAUTHORIZED, exc.message)
    return ContractApiError(INVALID_REQUEST, exc.message)
