"""MinerU 解析器：PDF / Office / 图片优先走私有化 MinerU，显式开启时可兜底公网 mineru.net。

为什么是同步实现：``DocumentParser.parse`` 本来就在解析线程池里执行，MinerU 的
“提交 + 上传 + 轮询”（分钟级）会一直占住该线程——这正是独立线程池的用途，无需再包协程。

本模块只做 MinerU 结果到项目解析产物的映射与启动期注册；字节中转临时文件、
私有 SDK 调用、公网兜底协议、结果物化与分页渲染都由
:class:`app.core.clients.mineru.MineruClient` 承担。
"""

from pathlib import Path

from app.config.setting import settings
from app.core.clients.mineru import MineruClient
from app.core.logger import logger

from .parsers import ParsedDocument, ParsedImage, ParsedPage, register_parser

# MinerU 支持且本地内置解析器不覆盖的类型（.txt/.md/.html 仍走本地，省一次上传）。
# rtf/docm/xlsm/pptm 与 odf 会先被预处理转成 PDF，这里列出来是为了让上传白名单放行。
MINERU_SUFFIXES: tuple[str, ...] = (
    ".pdf",
    ".doc",
    ".docx",
    ".docm",
    ".ppt",
    ".pptx",
    ".pptm",
    ".xls",
    ".xlsx",
    ".xlsm",
    ".rtf",
    ".odt",
    ".ods",
    ".odp",
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".tif",
    ".tiff",
    ".webp",
)


class MineruDocumentParser:
    """MinerU 解析器（二进制/版面类文档的内容提取主路径）。"""

    name = "mineru"
    suffixes: tuple[str, ...] = MINERU_SUFFIXES

    def __init__(self, client: MineruClient | None = None) -> None:
        self._client = client

    def _client_or_default(self) -> MineruClient:
        """取注入的客户端；未注入时惰性创建一次并复用。"""
        if self._client is None:
            self._client = MineruClient()
        return self._client

    def parse(self, path: Path, data: bytes | None) -> ParsedDocument:
        """解析单个文档并组装项目内解析产物。

        Args:
            path: 文档路径（保留文件名与后缀）。
            data: 调用方已持有的字节；为空时直接读取 ``path``。

        Returns:
            ParsedDocument: 正文、规范分页、版面块、图片与原始 Middle JSON。
        """
        result = self._client_or_default().extract(path, data=data)
        return ParsedDocument(
            text=result.markdown,
            source=path.name,
            suffix=path.suffix.lower(),
            meta={
                "parser": self.name,
                "mode": result.mode,
                "model": result.model,
                "task_id": result.task_id,
                "pages": result.page_count,
                "parse_elapsed_ms": result.elapsed_ms,
                "provider": getattr(result, "provider", "private"),
            },
            pages=[
                ParsedPage(page_no=page.page_no, markdown=page.markdown)
                for page in result.pages
            ],
            content_list=list(result.content_list),
            images=[ParsedImage(name=image.name, data=image.data) for image in result.images],
            middle_json=dict(result.middle_json),
        )


def install_mineru_parser(parser: MineruDocumentParser | None = None) -> MineruDocumentParser | None:
    """按配置安装 MinerU 解析器（MINERU_ENABLE=true 时接管二进制文档后缀）。

    幂等：同名解析器重复注册会被替换，不会在注册表里堆叠。

    Args:
        parser: 可选注入的解析器实例（测试用）；为空时创建默认实例。

    Returns:
        MineruDocumentParser | None: 已安装的解析器；未启用时为 None。
    """
    if not settings.MINERU_ENABLE:
        logger.info("==== MinerU 解析未启用（MINERU_ENABLE=false），PDF/Office/图片将提示「暂不支持解析」 ====")
        return None

    installed = parser or MineruDocumentParser(client=MineruClient())
    register_parser(installed, prepend=True)
    logger.info(
        "==== MinerU 解析已接管 {}（私有服务 {}，档位 {}，并发上限 {}，公网兜底 {}）====",
        "/".join(installed.suffixes),
        settings.MINERU_BASE_URL,
        settings.MINERU_TIER,
        settings.MINERU_MAX_CONCURRENCY,
        "已开启（mineru.net）" if settings.MINERU_FALLBACK_ENABLE else "关闭",
    )
    return installed
