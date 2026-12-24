"""公网 mineru.net v4 兜底适配器回归测试。

不连公网：用 ``httpx.MockTransport`` 模拟申请上传地址、预签名上传、轮询与结果包下载，
覆盖协议细节、结果包解析、token 不泄漏给预签名地址及错误映射。
"""

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import status

from app.core.clients.mineru_online import (
    MineruOnlineClient,
    MineruOnlineConfig,
    MineruOnlineError,
)


def _result_zip(
    *,
    markdown: str = "# 第一章\n\n第一页正文。",
    content_list: Any = None,
    layout: Any = None,
    images: dict[str, bytes] | None = None,
) -> bytes:
    """构造最小公网结果包（full.md / *_content_list.json / layout.json / images）。"""
    if content_list is None:
        content_list = [
            {"type": "title", "text": "第一章", "text_level": 1, "page_idx": 0},
            {"type": "text", "text": "第一页正文。", "page_idx": 0},
            {
                "type": "image",
                "img_path": "images/fig.png",
                "image_caption": ["图一"],
                "page_idx": 1,
            },
        ]
    if layout is None:
        layout = {"pdf_info": [{"page_idx": 0}, {"page_idx": 1}]}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("full.md", markdown)
        archive.writestr(
            "a_content_list.json", json.dumps(content_list, ensure_ascii=False)
        )
        archive.writestr("layout.json", json.dumps(layout, ensure_ascii=False))
        archive.writestr("a_model.json", "{}")
        for name, payload in (images or {"images/fig.png": b"png"}).items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _config(**overrides: Any) -> MineruOnlineConfig:
    """启用态公网兜底配置（测试用假 token，不涉及真实凭据）。"""
    values: dict[str, Any] = {
        "enabled": True,
        "base_url": "https://mineru.net/api/v4",
        "api_token": "test-token",
        "model": "vlm",
        "is_ocr": True,
        "language": "ch",
        "timeout": 10.0,
        "max_concurrency": 1,
    }
    values.update(overrides)
    return MineruOnlineConfig(**values)


def _client(handler: Any, **config_overrides: Any) -> MineruOnlineClient:
    """用 MockTransport 驱动在线客户端，轮询间隔置零避免测试等待。"""
    return MineruOnlineClient(
        _config(**config_overrides),
        transport=httpx.MockTransport(handler),
        poll_interval=0.0,
    )


def test_online_extract_uploads_polls_downloads_and_maps_pages(tmp_path: Path) -> None:
    """完整协议链路：Bearer 只用于 mineru.net API，预签名上传/下载不带 token。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    zip_bytes = _result_zip()
    requests: list[httpx.Request] = []
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST" and request.url.path == "/api/v4/file-urls/batch":
            assert request.headers["authorization"] == "Bearer test-token"
            payload = json.loads(request.content)
            assert payload["files"] == [{"name": "a.pdf", "is_ocr": True}]
            assert payload["model_version"] == "vlm"
            assert payload["language"] == "ch"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch-1",
                        "file_urls": ["https://upload.example.com/put?sig=secret"],
                    },
                },
            )
        if request.method == "PUT" and request.url.host == "upload.example.com":
            assert "authorization" not in request.headers
            assert request.read() == b"%PDF-1.4"
            return httpx.Response(200)
        if request.method == "GET" and request.url.path == "/api/v4/extract-results/batch/batch-1":
            assert request.headers["authorization"] == "Bearer test-token"
            polls["count"] += 1
            if polls["count"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "extract_result": [{"file_name": "a.pdf", "state": "running"}]
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "file_name": "a.pdf",
                                "state": "done",
                                "full_zip_url": "https://cdn.example.com/result.zip?sign=secret",
                                "extract_progress": {"total_pages": 3},
                            }
                        ]
                    },
                },
            )
        if request.method == "GET" and request.url.host == "cdn.example.com":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=zip_bytes)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    result = _client(handler).extract(source)

    assert result.markdown == "# 第一章\n\n第一页正文。"
    assert result.filename == "a.pdf"
    assert result.task_id == "batch-1"
    assert result.mode == "vlm"
    assert result.model == "mineru.net-vlm"
    assert result.page_count == 3
    assert [page.page_no for page in result.pages] == [1, 2, 3]
    assert result.pages[0].markdown == "# 第一章\n\n第一页正文。"
    assert result.pages[1].markdown == "![图一](images/fig.png)"
    assert result.pages[2].markdown == ""
    assert result.content_list[0]["type"] == "title"
    assert result.middle_json == {"pdf_info": [{"page_idx": 0}, {"page_idx": 1}]}
    assert [(image.name, image.data) for image in result.images] == [
        ("images/fig.png", b"png")
    ]
    assert polls["count"] == 2
    assert [request.method for request in requests] == ["POST", "PUT", "GET", "GET", "GET"]


def test_online_extract_requires_enabled_token_and_mineru_host(tmp_path: Path) -> None:
    """配置不完整或基址不是 mineru.net 时不发请求，避免 token 外泄。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("invalid config must not send request")

    cases = [
        {"enabled": False},
        {"api_token": ""},
        {"base_url": "https://evil.example.com/api/v4"},
        {"base_url": "http://mineru.net/api/v4"},
        {"timeout": 0},
    ]
    for overrides in cases:
        with pytest.raises(MineruOnlineError) as excinfo:
            _client(handler, **overrides).extract(source)
        assert excinfo.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "test-token" not in excinfo.value.msg


def test_online_extract_maps_auth_failure_without_leaking_token(tmp_path: Path) -> None:
    """上游鉴权错误映射为 503，文案只提示检查 token 配置。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": "A0202", "msg": "invalid token", "data": None})

    with pytest.raises(MineruOnlineError) as excinfo:
        _client(handler).extract(source)

    assert excinfo.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert excinfo.value.reason == "auth"
    assert "MINERU_FALLBACK_API_TOKEN" in excinfo.value.msg
    assert "test-token" not in excinfo.value.msg


def test_online_extract_maps_failed_state_and_timeout(tmp_path: Path) -> None:
    """任务 failed 映射 502；网络超时映射 504。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")

    def failed_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"batch_id": "b1", "file_urls": ["https://u.example.com/a"]}},
            )
        if request.method == "PUT":
            return httpx.Response(200)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "extract_result": [
                        {"file_name": "a.pdf", "state": "failed", "err_msg": "parse failed"}
                    ]
                },
            },
        )

    with pytest.raises(MineruOnlineError) as failed:
        _client(failed_handler).extract(source)
    assert failed.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert failed.value.reason == "parse_failed"
    assert "parse failed" in failed.value.msg

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    with pytest.raises(MineruOnlineError) as timed_out:
        _client(timeout_handler).extract(source)
    assert timed_out.value.status_code == status.HTTP_504_GATEWAY_TIMEOUT
    assert timed_out.value.reason == "timeout"
    assert "超时" in timed_out.value.msg


def test_online_extract_maps_transport_error_and_missing_markdown(tmp_path: Path) -> None:
    """网络异常映射 503；结果包缺正文映射 502。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")

    def transport_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect")

    with pytest.raises(MineruOnlineError) as transport:
        _client(transport_handler).extract(source)
    assert transport.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert transport.value.reason == "transport"

    empty_zip = _result_zip(markdown="")
    calls = {"post": 0}

    def empty_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            calls["post"] += 1
            return httpx.Response(
                200,
                json={"code": 0, "data": {"batch_id": "b1", "file_urls": ["https://u.example.com/a"]}},
            )
        if request.method == "PUT":
            return httpx.Response(200)
        if request.url.host == "mineru.net":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "file_name": "a.pdf",
                                "state": "done",
                                "full_zip_url": "https://cdn.example.com/result.zip",
                                "extract_progress": {"total_pages": 1},
                            }
                        ]
                    },
                },
            )
        return httpx.Response(200, content=empty_zip)

    with pytest.raises(MineruOnlineError) as empty:
        _client(empty_handler).extract(source)
    assert empty.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert empty.value.reason == "empty"
    assert calls["post"] == 1
