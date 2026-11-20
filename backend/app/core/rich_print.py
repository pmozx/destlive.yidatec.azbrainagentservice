"""无颜色的数据美化：把对象渲染成适合写进日志文件的多行字符串。

只保留 :func:`pretty_log`。同模块原有的彩色打印、Markdown 渲染、JSON 格式化与文件读写
函数在全仓没有调用方，已删除；需要时从版本历史取回。
"""

from typing import Any

from rich.console import Console
from rich.pretty import Pretty

# color_system=None 表示不输出 ANSI 颜色，日志文件里不会出现转义序列
_console = Console(width=120, color_system=None)


def pretty_log(data: Any, indent_guides: bool = False, expand_all: bool = True) -> str:
    """把对象渲染成适合日志文件的多行字符串（无 ANSI 颜色）。

    Args:
        data: 待渲染对象，rich 会按类型选择缩进、表格或树形展开。
        indent_guides: 是否绘制缩进引导线。
        expand_all: 是否强制容器展开为多行，而不是折成一行。

    Returns:
        str: 渲染结果，末尾带换行，可直接拼接进日志消息。

    Examples:
        >>> logger.info(f"人员信息:\\n{pretty_log(user_data)}")
    """
    with _console.capture() as capture:
        _console.print(Pretty(data, indent_guides=indent_guides, expand_all=expand_all))
    return capture.get()
