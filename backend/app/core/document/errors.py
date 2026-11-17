"""文档预处理异常：继承业务异常基类，流水线台账与调用方可直接复用 ``msg``。

状态码只是兜底语义（后台任务不会把 status_code 回给调用方），真正的用户话术
由 ``msg`` 决定；需要区分「加密 / 超时 / 不可用」时按类型捕获即可。
"""

from fastapi import status

from app.core.exceptions import CustomException


class DocumentPreprocessError(CustomException):
    """预处理基类：默认按不可处理的请求（400）处理。"""


class UnsupportedDocumentError(DocumentPreprocessError):
    """内容与扩展名不符、或格式不在支持范围。"""

    def __init__(self, msg: str = "文件内容与扩展名不符，无法识别格式。") -> None:
        super().__init__(msg=msg, status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)


class OfficeUnavailableError(DocumentPreprocessError):
    """运行环境没有可用的 LibreOffice。"""

    def __init__(self, msg: str = "文档转换服务不可用（未安装 LibreOffice）。") -> None:
        super().__init__(msg=msg, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


class PasswordProtectedError(DocumentPreprocessError):
    """Office / PDF 带密码，无法在无人值守场景打开。"""

    def __init__(self, msg: str = "文档已加密，请去除密码后重试。") -> None:
        super().__init__(msg=msg, status_code=status.HTTP_400_BAD_REQUEST)


class OfficeTimeoutError(CustomException, TimeoutError):
    """转换超时：同时继承 ``TimeoutError``，流水线会据此生成 ``<STEP>_Timeout`` 失败码。"""

    def __init__(self, msg: str = "文档转换超时，请拆分文档或稍后重试。") -> None:
        super().__init__(msg=msg, status_code=status.HTTP_504_GATEWAY_TIMEOUT)


class OfficeConversionError(DocumentPreprocessError):
    """转换进程失败、输出为空或不是合法 PDF。"""

    def __init__(self, msg: str = "文档转换失败，文件可能已损坏或格式不受支持。") -> None:
        super().__init__(msg=msg, status_code=status.HTTP_400_BAD_REQUEST)
