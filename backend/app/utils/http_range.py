"""文件响应的 Range 支持：pdf.js 按块拉取，整包回吐会让大文档重复下载。

首字节与总长都在内存里，切片即可，不必再做流式改造；解析预览与发布态预览共用这一份，
避免单区间解析在两处各写一遍、各自漏掉后缀区间 ``bytes=-N``。
"""

from urllib.parse import quote

from fastapi import status
from starlette.requests import Request
from starlette.responses import Response


def build_file_response(
    request: Request,
    content: bytes,
    *,
    media_type: str,
    filename: str,
    inline: bool = True,
) -> Response:
    """按请求头 ``Range`` 返回 200 或 206；文件名用 RFC 5987 编码，中文不炸头。

    Args:
        request: 原请求，只读取 ``Range`` 头。
        content: 完整文件字节；区间在内存里切，不依赖流式读取。
        media_type: 响应的 MIME 类型。
        filename: 下载/内联文件名（支持非 ASCII）。
        inline: true 走浏览器内联预览，false 触发附件下载。
    """
    total = len(content)
    disposition = "inline" if inline else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "private, max-age=60",
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
    }
    range_header = (request.headers.get("range") or "").strip()
    if range_header.startswith("bytes=") and total > 0:
        try:
            spec = range_header.removeprefix("bytes=").split(",")[0]
            start_text, _, end_text = spec.partition("-")
            if start_text:
                start = int(start_text)
                end = int(end_text) if end_text else total - 1
            else:  # 后缀区间 bytes=-N：取最后 N 字节
                start = max(0, total - int(end_text))
                end = total - 1
        except ValueError:
            start, end = 0, total - 1
        start = max(0, min(start, total - 1))
        end = max(start, min(end, total - 1))
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        return Response(
            content=content[start : end + 1],
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            media_type=media_type,
            headers=headers,
        )
    return Response(content=content, media_type=media_type, headers=headers)
