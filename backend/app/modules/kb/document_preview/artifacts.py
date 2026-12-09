"""发布态预览的对象存储读写：发布时归档、预览时读取、原件兜底读取。

同步阻塞（boto3 走网络），调用方一律用 ``asyncio.to_thread`` 包一层。
对象存储未启用时归档直接跳过，预览走解析产物 / 原件回退链。
"""

from app.core.clients.s3 import S3Client, get_s3_client
from app.core.logger import logger
from app.modules.kb.parse_job.artifacts import artifacts_available

from .paths import publication_pdf_key


def publication_archive_available() -> bool:
    """发布态归档与原件的读取能力：与解析产物同一口径（仅取决于 S3 是否接入）。"""
    return artifacts_available()


def archive_publication_pdf(
    publication_id: str,
    revision: int,
    data: bytes,
    *,
    client: S3Client | None = None,
) -> str:
    """把发布版本对应的归一化 PDF 归档到发布单元作用域，返回对象键。

    Args:
        publication_id: 发布单元 ID。
        revision: 版本号；同一发布单元的不同版本互不覆盖。
        data: 归一化 PDF 字节。
        client: 可注入的存储客户端（测试用）；留空用单例。
    """
    bucket = client or get_s3_client()
    key = publication_pdf_key(publication_id, revision)
    bucket.upload_bytes(data, key, content_type="application/pdf")
    logger.info("发布态预览 PDF 已归档：publication={} revision={} key={}", publication_id, revision, key)
    return key


def publication_pdf_exists(object_key: str, *, client: S3Client | None = None) -> bool:
    """归档对象是否仍在（可能被生命周期策略清理）。

    Args:
        object_key: 归档对象键。
        client: 可注入的存储客户端（测试用）；留空用单例。
    """
    return (client or get_s3_client()).file_exists(object_key)


def load_publication_pdf(object_key: str, *, client: S3Client | None = None) -> bytes:
    """读取发布态归档 PDF。

    Args:
        object_key: 归档对象键。
        client: 可注入的存储客户端（测试用）；留空用单例。
    """
    return (client or get_s3_client()).download_bytes(object_key)


def source_object_exists(object_key: str, *, client: S3Client | None = None) -> bool:
    """原件对象是否仍在。

    Args:
        object_key: 原件对象键。
        client: 可注入的存储客户端（测试用）；留空用单例。
    """
    return (client or get_s3_client()).file_exists(object_key)


def load_source_object(object_key: str, *, client: S3Client | None = None) -> bytes:
    """读取原件字节（非 PDF 文档预览的回退）。

    Args:
        object_key: 原件对象键。
        client: 可注入的存储客户端（测试用）；留空用单例。
    """
    return (client or get_s3_client()).download_bytes(object_key)
