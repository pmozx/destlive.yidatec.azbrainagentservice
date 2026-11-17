"""文档预处理工具包：类型嗅探、LibreOffice 高保真转换、编码归一。

对外只需要 :class:`DocumentPreprocessor`；``sniff`` / ``converter`` 的细粒度能力
供启动自检与测试直接使用。
"""

from app.core.document.converter import LibreOfficeConverter, OfficeConversion
from app.core.document.errors import (
    DocumentPreprocessError,
    OfficeConversionError,
    OfficeTimeoutError,
    OfficeUnavailableError,
    PasswordProtectedError,
    UnsupportedDocumentError,
)
from app.core.document.preprocess import DocumentPreprocessor, PreprocessedDocument
from app.core.document.sniff import (
    DocumentKind,
    decode_text,
    detect_document,
    is_office,
    office_family,
    real_suffix,
)

__all__ = [
    "DocumentKind",
    "DocumentPreprocessError",
    "DocumentPreprocessor",
    "LibreOfficeConverter",
    "OfficeConversion",
    "OfficeConversionError",
    "OfficeTimeoutError",
    "OfficeUnavailableError",
    "PasswordProtectedError",
    "PreprocessedDocument",
    "UnsupportedDocumentError",
    "decode_text",
    "detect_document",
    "is_office",
    "office_family",
    "real_suffix",
]
