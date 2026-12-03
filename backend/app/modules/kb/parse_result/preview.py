"""解析页图预览：渲染结果上传对象存储，读取时按需重新预签名（T2.4）。

口径：
- 页图不再落本地磁盘：上传到系统已集成的 S3 兼容对象存储（``app/core/clients/s3.py``），
  对象键为 ``parse-previews/<job_id>/page-<n>.png``（全局前缀由 ``S3_KEY_PREFIX`` 再加），
  对象键随产物一起落库（``pages[*].object_key``）；
- `#02` 返回的 ``image_url`` 是对象存储的**预签名 GET URL**，有效期取
  ``PARSE_PREVIEW_TTL_SECONDS``；调用方不需要携带契约签名头即可预览；
- 预签名 URL 会过期，所以每次投影响应都按 ``object_key`` 重新签发（``refresh_pages``）；
  旧产物没有 ``object_key`` 时原样回放库里那份 URL，属历史数据，不再续签；
- 关掉 ``PARSE_PREVIEW_ENABLE`` 或未接入对象存储（``S3_ENABLE=false``）时返回 ``[]``——
  能力缺失按契约返回空数组，不伪造图像地址；
- 预渲染只跑前几页，其余页由管理端按需接口单页补：写的是同一套对象键，所以「没预渲染」
  不等于「看不了」，也不会出现一份页的两个版本（见 :func:`page_image_row` /
  :func:`store_page_image`）。
"""

import re
from typing import Any

from app.config.setting import settings
from app.core.clients.s3 import S3Client, S3ClientError, get_s3_client
from app.core.logger import logger
from app.core.rag.page_render import RenderedPage

# 对象键前缀：与桶内的文档原件等隔离，便于按生命周期策略单独清理
_KEY_PREFIX = "parse-previews"

# 已下线的本地预览路由（旧产物里存的是这种地址），投影时识别出来并丢弃
_LEGACY_PREVIEW_PATH = "/previews/parse/"

# ``job_id`` 来自调用方，做白名单替换，杜绝 ``../`` 之类的键穿越
_UNSAFE_JOB_ID = re.compile(r"[^A-Za-z0-9._-]")


def preview_available() -> bool:
    """是否具备页图能力：开关打开且对象存储已接入。"""
    return bool(settings.PARSE_PREVIEW_ENABLE and settings.S3_ENABLE)


def _object_key(job_id: str, page_no: int) -> str:
    """页图对象键（不含 ``S3_KEY_PREFIX``，与 ``presign_get`` 的入参口径一致）。"""
    return f"{_KEY_PREFIX}/{_UNSAFE_JOB_ID.sub('_', job_id)}/page-{page_no}.png"


def _geometry_meta(page: RenderedPage) -> dict[str, str]:
    """把宽高写进对象元数据：预渲染与按需渲染共用，任一侧产出的图都能被快路径读回。"""
    return {"width": str(page.width), "height": str(page.height)}


def _meta_int(meta: dict[str, str], key: str) -> int | None:
    """元数据里的宽高：存的是字符串，脏值当「读不到」处理（交给调用方重渲染）。"""
    try:
        return int(meta.get(key) or "")
    except ValueError:
        return None


def upload_pages(
    job_id: str,
    pages: list[RenderedPage],
    *,
    ttl_seconds: int | None = None,
    client: S3Client | None = None,
) -> list[dict[str, Any]]:
    """上传渲染结果并返回契约 ``pages`` 结构；未启用页图能力时返回空列表。

    同步阻塞（boto3 上传走网络），调用方请用 ``asyncio.to_thread`` 包一层。
    整批上传不做部分成功：任一张失败都抛异常，由上层降级成「未返回预览图」的告警，
    避免调用方拿到一半可用一半 404 的页图数组。

    Args:
        job_id: 解析任务标识。
        pages: 渲染结果（只含预渲染的那几页）。
        ttl_seconds: 预签名有效期；留空取 ``PARSE_PREVIEW_TTL_SECONDS``。
        client: 对象存储客户端；缺省用全局单例。

    Returns:
        list[dict[str, Any]]: 契约 ``pages`` 结构，另带仅内部使用的 ``object_key``。
    """
    if not pages or not preview_available():
        return []

    bucket = client or get_s3_client()
    expire = settings.PARSE_PREVIEW_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    rows: list[dict[str, Any]] = []
    for page in pages:
        key = _object_key(job_id, page.page_no)
        bucket.upload_bytes(page.data, key, content_type="image/png", metadata=_geometry_meta(page))
        rows.append(
            {
                "page_no": page.page_no,
                "width": page.width,
                "height": page.height,
                "image_url": bucket.presign_get(key, expires_in=expire),
                # 内部字段：只用于读取时重新签发，投影响应前由 refresh_pages 去掉
                "object_key": key,
            }
        )
    logger.info("解析页图已上传对象存储：job_id={} 共 {} 页", job_id, len(rows))
    return rows


def page_image_row(
    job_id: str,
    page_no: int,
    *,
    ttl_seconds: int | None = None,
    client: S3Client | None = None,
) -> dict[str, Any] | None:
    """按需页图的快路径：对象已存在就只重新预签名，既不渲染也不下归档 PDF。

    宽高取自上传时写进对象的元数据（见 :func:`upload_pages` 与 :func:`store_page_image`）：
    一次 HEAD 就能回完四个字段，不必为了「已经存在的一张图」再下一遍归档 PDF。
    回报 ``None`` 表示「这张图不能直接回」：对象不存在（含存储层报错），或它是本次
    改动之前渲染的、没留下宽高元数据——后者重渲染一次就自愈（写同一个对象键）。

    Args:
        job_id: 解析任务标识。
        page_no: 页码（从 1 起）。
        ttl_seconds: 预签名有效期；留空取 ``PARSE_PREVIEW_TTL_SECONDS``。
        client: 对象存储客户端；缺省用全局单例。

    Returns:
        dict[str, Any] | None: ``page_no/width/height/image_url``；拿不到时为 ``None``。
    """
    if not preview_available():
        return None

    bucket = client or get_s3_client()
    key = _object_key(job_id, page_no)
    try:
        meta = bucket.stat_object(key)["metadata"]
    except S3ClientError:
        # 对象不存在与桶都读不到：这里都归为「回不了」，渲染分支会给出更具体的错误
        return None
    if not meta:
        return None
    width, height = _meta_int(meta, "width"), _meta_int(meta, "height")
    if width is None or height is None:
        return None
    expire = settings.PARSE_PREVIEW_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    return {
        "page_no": page_no,
        "width": width,
        "height": height,
        "image_url": bucket.presign_get(key, expires_in=expire),
    }


def store_page_image(
    job_id: str,
    page: RenderedPage,
    *,
    ttl_seconds: int | None = None,
    client: S3Client | None = None,
) -> dict[str, Any]:
    """把按需渲染的那一页写进与预渲染同一个对象键，返回对外四字段。

    同步阻塞（上传走网络），调用方放线程池。两个客户端同时请求同一页时允许各渲染一次：
    后写覆盖同键，两张图内容一致，所以结果与先后无关。

    Args:
        job_id: 解析任务标识。
        page: 单页渲染结果。
        ttl_seconds: 预签名有效期；留空取 ``PARSE_PREVIEW_TTL_SECONDS``。
        client: 对象存储客户端；缺省用全局单例。

    Returns:
        dict[str, Any]: ``page_no/width/height/image_url``（不含内部的 object_key）。
    """
    bucket = client or get_s3_client()
    key = _object_key(job_id, page.page_no)
    expire = settings.PARSE_PREVIEW_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    bucket.upload_bytes(page.data, key, content_type="image/png", metadata=_geometry_meta(page))
    return {
        "page_no": page.page_no,
        "width": page.width,
        "height": page.height,
        "image_url": bucket.presign_get(key, expires_in=expire),
    }


def refresh_pages(
    pages: list[dict[str, Any]],
    *,
    ttl_seconds: int | None = None,
) -> list[dict[str, Any]]:
    """把落库的页图数组投影成对外结构：按 ``object_key`` 重签 URL，并去掉内部字段。

    ``presign_get`` 只做本地签名计算，不发网络请求，因此可直接在同步投影函数里调用。
    对象存储不可用时保留库里那份 URL（可能已过期），只告警，不影响整个 ``#02`` 响应。
    """
    if not pages:
        return []

    expire = settings.PARSE_PREVIEW_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    available = preview_available()
    client: S3Client | None = None
    rows: list[dict[str, Any]] = []
    for page in pages:
        item = {key: value for key, value in page.items() if key != "object_key"}
        object_key = str(page.get("object_key") or "").strip()
        if object_key:
            if available:
                try:
                    client = client or get_s3_client()
                    item["image_url"] = client.presign_get(object_key, expires_in=expire)
                except Exception as exc:  # noqa: BLE001 预览失败不影响解析结果
                    logger.warning("页图预签名失败（object_key={}）：{}", object_key, exc)
        elif _LEGACY_PREVIEW_PATH in str(page.get("image_url") or ""):
            # 旧版本的本地静态预览路由已下线，宁可不返回，也不回放必然 404 的链接
            logger.info("跳过旧版本本地页图（job_id 不可追溯，object_key 缺失）：{}", page.get("page_no"))
            continue
        rows.append(item)
    return rows
