"""发布态预览的路径与对象键口径（相对 API 前缀，供提示词/前端/GSI 共用）。"""

import re

#: 发布单元预览归档前缀：按发布单元与版本隔离，回退查询只需这一个键
_PUBLICATION_PREFIX = "kb-documents"
# 发布单元 ID 来自外部，做白名单替换，杜绝 ``../`` 之类的键穿越
_UNSAFE_ID = re.compile(r"[^A-Za-z0-9._-]")


def publication_preview_path(publication_id: str, page: int = 1, revision: int | None = None) -> str:
    """引用条目里的预览路径：同源接口，前端/GSI 各自补自己的 API 前缀。

    Args:
        publication_id: 发布单元 ID；非法字符替换为下划线，避免路径穿越。
        page: 命中页码（从 1 起），只作为阅读器定位提示。
        revision: 引用时的版本号；传入后预览固定到该历史版本，省略则看当前生效版本。
    """
    safe_id = _UNSAFE_ID.sub("_", publication_id or "")
    path = f"/kb/documents/{safe_id}/preview?page={max(1, int(page))}"
    if revision is not None and int(revision) > 0:
        path += f"&revision={int(revision)}"
    return path


def publication_pdf_key(publication_id: str, revision: int) -> str:
    """发布时归档的归一化 PDF 对象键（与解析任务前缀隔离，便于单独配生命周期）。

    Args:
        publication_id: 发布单元 ID；非法字符替换为下划线。
        revision: 版本号；同一发布单元的不同版本互不覆盖。
    """
    safe_id = _UNSAFE_ID.sub("_", publication_id or "")
    return f"{_PUBLICATION_PREFIX}/{safe_id}/{max(0, int(revision))}/normalized.pdf"
