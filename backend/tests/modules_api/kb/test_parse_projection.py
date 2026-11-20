"""`#01` / `#02` 响应投影：产物按契约字段收窄，内部台账不外泄。"""

from app.modules.kb.parse_job.service import ParseJobSnapshot
from app.modules_api.base.errors import PARSE_FAILED
from app.modules_api.kb.parse.service import status_response


def test_succeeded_result_drops_backstage_keys() -> None:
    """后台的 ``edited`` / ``edited_time`` 与页图 ``object_key`` 都不进 `#02`。"""
    snapshot = ParseJobSnapshot(
        job_id="parse-1",
        status="succeeded",
        progress=100,
        file_meta={"file_name": "vpn.pdf"},
        chunks=[
            {
                "seq": 1,
                "content": "在服务台提交 VPN 申请。",
                "source_type": "text",
                "edited": True,
                "edited_time": "2026-11-20T10:00:00Z",
            }
        ],
        pages=[
            {
                "page_no": 1,
                "width": 600,
                "height": 800,
                "image_url": "https://s3.example.com/page-1.png",
                "object_key": "parse-previews/parse-1/page-1.png",
            }
        ],
        suggested={"title": "VPN 手册", "tags": ["VPN"]},
        suggested_doc_type="SOP",
    )

    dumped = status_response(snapshot).model_dump(mode="json", exclude_none=True)

    assert dumped["status"] == "succeeded"
    assert dumped["result"]["file_name"] == "vpn.pdf"
    assert dumped["result"]["suggested"] == {"title": "VPN 手册", "tags": ["VPN"]}
    assert dumped["result"]["chunks"][0] == {
        "seq": 1,
        "content": "在服务台提交 VPN 申请。",
        "source_type": "text",
    }
    assert "object_key" not in dumped["result"]["pages"][0]
    assert dumped["result"]["pages"][0]["image_url"]
    assert dumped["result"]["warnings"] == []


def test_blank_file_name_is_omitted() -> None:
    """文件名只有空白时不伪造 `file_name`：契约里它是可选字段，缺就是缺。"""
    snapshot = ParseJobSnapshot(job_id="parse-2", status="succeeded", progress=100, file_meta={"file_name": "  "})

    dumped = status_response(snapshot).model_dump(mode="json", exclude_none=True)

    assert "file_name" not in dumped["result"]


def test_failed_status_falls_back_to_parse_failed() -> None:
    """任务失败只带错误码与话术，不回产物；`error_code` 缺失时兜底 `PARSE_FAILED`。"""
    snapshot = ParseJobSnapshot(job_id="parse-3", status="failed", progress=100, file_meta={})

    body = status_response(snapshot)

    assert body.error_code == PARSE_FAILED
    assert body.error_message
    assert body.result is None


def test_running_status_carries_only_progress() -> None:
    """解析中不出现 `result` 与错误字段：`response_model_exclude_none` 会整键省略。"""
    snapshot = ParseJobSnapshot(job_id="parse-4", status="running", progress=40, file_meta={})

    dumped = status_response(snapshot).model_dump(mode="json", exclude_none=True)

    assert dumped == {"job_id": "parse-4", "status": "running", "progress": 40}
