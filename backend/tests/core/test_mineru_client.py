"""私有化 MinerU 客户端回归测试：官方 SDK 结果收敛、错误映射、超时取消与解析器装配。

不连真实服务：用真实官方 ``ParseResult`` 构造结果，SDK 构造与调用用替身注入。
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mineru.parser import ParseResult

from app.config.setting import settings
from app.core.clients.mineru import MineruClient, MineruDocument, MineruImage, MineruPage
from app.core.clients.mineru_online import (
    MineruOnlineConfig,
    MineruOnlineError,
    MineruOnlinePage,
    MineruOnlineResult,
)
from app.core.exceptions import CustomException
from app.core.rag.mineru import MineruDocumentParser
from app.core.rag.parsers import ParsedPage


def _middle_json(
    *, tier: str = "standard", page_count: int = 2, empty_pages: tuple[int, ...] = ()
) -> dict[str, Any]:
    """构造一份最小可用的 MiddleJson 2.0（文本页；可按页号留空），供官方 ParseResult 解析。"""
    return {
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.4.6"}},
        "extensions": {"mineru": {"tier": tier, "parse_mode": "txt"}},
        "pages": [
            {
                "page_idx": index,
                "blocks": [] if index in empty_pages else [
                    {
                        "type": "text",
                        "index": 0,
                        "bbox": [0.1, 0.1 + index * 0.1, 0.9, 0.2 + index * 0.1],
                        "content": [{"type": "text", "content": f"Page {index} text"}],
                    }
                ],
            }
            for index in range(page_count)
        ],
        "is_full_document": True,
        "schema": "docvortex.middle",
        "schema_version": "2.0",
    }


def _client(**kwargs: Any) -> MineruClient:
    """构造指向本机私有端口、不依赖 dev env 取值的客户端。"""
    defaults: dict[str, Any] = {
        "base_url": "http://127.0.0.1:8000",
        "api_key": "",
        "tier": "standard",
        "ocr_mode": "auto",
        "timeout": 10,
        # 单测默认关闭公网兜底，避免读到环境里的真实 token 后发起联网请求
        "online_config": MineruOnlineConfig(enabled=False, api_token=""),
    }
    defaults.update(kwargs)
    return MineruClient(**defaults)


def test_to_document_maps_official_result() -> None:
    """官方 ParseResult 经 save + render 收敛为项目文档，页结构与元数据取官方 typed 结果。"""
    client = _client()
    result = ParseResult.from_dict(_middle_json(tier="standard", page_count=2))

    doc = client._to_document(result, filename="a.pdf", elapsed_ms=42)

    assert doc.markdown == "Page 0 text\n\nPage 1 text"
    assert doc.pages == (
        MineruPage(page_no=1, markdown="Page 0 text"),
        MineruPage(page_no=2, markdown="Page 1 text"),
    )
    assert [item["page_idx"] for item in doc.content_list] == [0, 1]
    assert [item["text"] for item in doc.content_list] == ["Page 0 text", "Page 1 text"]
    assert doc.page_count == 2
    assert doc.mode == "standard"
    assert doc.model == "mineru-4.4.6"
    assert doc.task_id == ""
    assert doc.elapsed_ms == 42
    assert doc.middle_json["schema"] == "docvortex.middle"


def test_to_document_keeps_empty_pages_in_canonical_structure() -> None:
    """空页保留在规范化页结构里（page_no 连续、markdown 为空串），保证后续页标记不偏移。"""
    result = ParseResult.from_dict(_middle_json(tier="basic", page_count=3, empty_pages=(1,)))

    doc = _client(tier="basic")._to_document(result, filename="a.pdf", elapsed_ms=1)

    assert [page.page_no for page in doc.pages] == [1, 2, 3]
    assert [page.markdown for page in doc.pages] == ["Page 0 text", "", "Page 2 text"]
    assert doc.page_count == 3


def test_to_document_collects_image_members() -> None:
    """结果包里除三份文本外的成员按相对路径与字节收成图片，供归档落盘。"""
    client = _client()

    class _FakeResult:
        def save(self, writer: Any) -> None:
            writer.write_string("markdown.md", "正文 ![](images/page_0_image_1.png)")
            writer.write_string("middle_json.json", json.dumps(_middle_json(page_count=1), ensure_ascii=False))
            writer.write_string("structured_content.json", "{}")
            writer.write("images/page_0_image_1.png", b"png-bytes")

    doc = client._to_document(_FakeResult(), filename="a.pdf", elapsed_ms=1)

    assert doc.images == (MineruImage(name="images/page_0_image_1.png", data=b"png-bytes"),)


def test_extract_propagates_private_sdk_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """客户端只传私有服务地址/密钥/档位，禁用 SDK 内置超时，打开远端取消与图片恢复。"""
    import mineru.parser as parser_module

    captured: dict[str, Any] = {}
    fake_result = ParseResult.from_dict(_middle_json(tier="flash", page_count=1))

    class _FakeApiParser:
        latest: "_FakeApiParser | None" = None

        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)
            self.cancel_on_cancel = False
            type(self).latest = self

        async def parse_async(
            self,
            path: str,
            *,
            duration_callback: Any = None,
            cancel_on_cancel: bool = False,
        ) -> ParseResult:
            self.cancel_on_cancel = cancel_on_cancel
            assert path.endswith("a.pdf")
            if duration_callback is not None:
                duration_callback(321.0)
            return fake_result

    monkeypatch.setattr(parser_module, "MinerUApiParser", _FakeApiParser)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    client = _client(api_key="secret", tier="flash", ocr_mode="ocr", timeout=5)

    doc = client.extract(source)

    assert captured == {
        "api_url": "http://127.0.0.1:8000",
        "api_key": "secret",
        "tier": "flash",
        "ocr_mode": "ocr",
        "include_images": True,
        "poll_timeout_seconds": None,
    }
    assert _FakeApiParser.latest is not None and _FakeApiParser.latest.cancel_on_cancel is True
    assert doc.mode == "flash"
    assert doc.elapsed_ms == 321
    assert doc.page_count == 1


def test_extract_bytes_stages_temp_file_with_original_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """字节输入由客户端写临时文件并保留原文件名，解析结束清理临时目录。"""
    import mineru.parser as parser_module

    captured: dict[str, Any] = {}
    fake_result = ParseResult.from_dict(_middle_json(page_count=1))

    class _FakeApiParser:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def parse_async(self, path: str, **kwargs: Any) -> ParseResult:
            file_path = Path(path)
            captured["name"] = file_path.name
            captured["parent"] = file_path.parent
            captured["bytes"] = file_path.read_bytes()
            return fake_result

    monkeypatch.setattr(parser_module, "MinerUApiParser", _FakeApiParser)
    client = _client()

    doc = client.extract(tmp_path / "report.pdf", data=b"%PDF-1.4")

    assert doc.page_count == 1
    assert captured["name"] == "report.pdf"
    assert captured["bytes"] == b"%PDF-1.4"
    assert not captured["parent"].exists()


def test_extract_timeout_maps_504_and_triggers_sdk_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """统一超时触发官方 parse_async 的取消分支，客户端映射为 504 并说明已请求取消远端任务。"""
    import mineru.parser as parser_module

    class _SlowParser:
        instances: list["_SlowParser"] = []

        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.cancelled = False
            type(self).instances.append(self)

        async def parse_async(
            self,
            path: str,
            *,
            duration_callback: Any = None,
            cancel_on_cancel: bool = False,
        ) -> ParseResult:
            assert cancel_on_cancel is True
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            raise AssertionError("slow parse should be cancelled")

    monkeypatch.setattr(parser_module, "MinerUApiParser", _SlowParser)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")

    with pytest.raises(CustomException) as excinfo:
        _client(timeout=0.05).extract(source)

    assert excinfo.value.status_code == 504
    assert "取消远端任务" in excinfo.value.msg
    assert _SlowParser.instances[-1].cancelled is True


@pytest.mark.parametrize(
    ("code", "status_code", "needle"),
    [
        ("invalid_api_key", 503, "MINERU_API_KEY"),
        ("quality_tier_unavailable", 502, "不会自动降档"),
        ("parse_failed", 502, "parse_failed"),
        ("timeout", 504, "取消远端任务"),
    ],
)
def test_translate_sdk_error_codes(code: str, status_code: int, needle: str) -> None:
    """官方私有异常的 code 映射到稳定状态码与可读文案，不泄漏公网/token 降级语义。"""

    class _FakeSdkError(Exception):
        def __init__(self) -> None:
            super().__init__(f"[{code}] boom")
            self.code = code
            self.message = "boom"

    exc = _client()._translate_error(_FakeSdkError(), "a.pdf")

    assert exc.status_code == status_code
    assert needle in exc.msg


def test_translate_transport_error_marks_unreachable() -> None:
    """传输阶段失败区分成「服务不可达」503，带上基址与重试次数便于排查。"""

    class _FakeTransportError(Exception):
        stage = "task submission"
        attempts = 3

    exc = _client()._translate_error(_FakeTransportError("connect failed"), "a.pdf")

    assert exc.status_code == 503
    assert "服务不可达" in exc.msg
    assert "127.0.0.1:8000" in exc.msg


def test_parser_assembles_pages_and_middle_json() -> None:
    """解析器把规范化页结构映射成 ParsedPage，并把 middle_json 原样交给归档步骤。"""

    class _StubClient:
        def extract(self, source: Path, *, data: bytes | None = None) -> MineruDocument:
            assert source.name == "a.pdf"
            assert data == b"%PDF-1.4"
            return MineruDocument(
                markdown="# 标题\n\n正文段落。",
                pages=(MineruPage(page_no=1, markdown="# 标题\n\n正文段落。"),),
                content_list=[{"type": "text", "text": "正文段落。", "page_idx": 0}],
                images=(MineruImage(name="images/page_0_image_1.png", data=b"png"),),
                page_count=1,
                filename=source.name,
                task_id="",
                mode="standard",
                model="mineru-4.4.6",
                elapsed_ms=9,
                middle_json={"schema": "docvortex.middle", "schema_version": "2.0", "pages": []},
            )

    parser = MineruDocumentParser(client=_StubClient())  # type: ignore[arg-type]
    document = parser.parse(Path("a.pdf"), b"%PDF-1.4")

    assert document.pages == [ParsedPage(page_no=1, markdown="# 标题\n\n正文段落。")]
    assert document.content_list[0]["page_idx"] == 0
    assert document.images[0].name == "images/page_0_image_1.png"
    assert document.middle_json["schema"] == "docvortex.middle"
    assert document.meta["mode"] == "standard"
    assert document.meta["model"] == "mineru-4.4.6"
    assert document.meta["task_id"] == ""
    assert document.meta["parse_elapsed_ms"] == 9
    assert document.meta["provider"] == "private"


def _online_config(**overrides: Any) -> MineruOnlineConfig:
    """测试用公网兜底配置（默认关闭，用例按需开启）。"""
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


def _failing_private_parser(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """把私有官方 parser 换成按指定 ``code`` 失败的替身。"""
    import mineru.parser as parser_module

    class _FailingParser:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def parse_async(self, path: str, **kwargs: Any) -> Any:
            error = RuntimeError("boom")
            error.code = code  # type: ignore[attr-defined]
            error.message = "boom"  # type: ignore[attr-defined]
            raise error

    monkeypatch.setattr(parser_module, "MinerUApiParser", _FailingParser)


def _stub_online_result(filename: str = "a.pdf") -> MineruOnlineResult:
    """公网兜底成功结果的最小替身。"""
    return MineruOnlineResult(
        markdown="# 公网正文",
        pages=(MineruOnlinePage(page_no=1, markdown="# 公网正文"),),
        content_list=[{"type": "text", "text": "公网正文", "page_idx": 0}],
        images=(),
        page_count=1,
        filename=filename,
        task_id="batch-1",
        mode="vlm",
        model="mineru.net-vlm",
        elapsed_ms=7,
        middle_json={"pages": [{"page_idx": 0}]},
    )


def test_extract_falls_back_to_online_on_private_parse_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """私有解析失败（资源/临时类）且显式开启兜底时，调用一次公网并标记 provider。"""
    import app.core.clients.mineru as mineru_module

    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    _failing_private_parser(monkeypatch, "parse_failed")
    calls: list[str] = []

    class _FakeOnlineClient:
        def __init__(self, config: MineruOnlineConfig) -> None:
            assert config.enabled is True
            assert config.api_token == "test-token"

        def extract(self, target: Path) -> MineruOnlineResult:
            calls.append(target.name)
            return _stub_online_result(target.name)

    monkeypatch.setattr(mineru_module, "MineruOnlineClient", _FakeOnlineClient)
    client = _client(online_config=_online_config())

    doc = client.extract(source)

    assert calls == ["a.pdf"]
    assert doc.provider == "mineru.net"
    assert doc.task_id == "batch-1"
    assert doc.model == "mineru.net-vlm"
    assert doc.middle_json == {"pages": [{"page_idx": 0}]}


@pytest.mark.parametrize("code", ["invalid_api_key", "quality_tier_unavailable"])
def test_extract_does_not_fall_back_on_auth_or_tier_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: str
) -> None:
    """鉴权/档位问题属于配置错误，不触发公网兜底。"""
    import app.core.clients.mineru as mineru_module

    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    _failing_private_parser(monkeypatch, code)
    calls: list[str] = []

    class _FakeOnlineClient:
        def __init__(self, config: MineruOnlineConfig) -> None:
            pass

        def extract(self, target: Path) -> MineruOnlineResult:
            calls.append(target.name)
            return _stub_online_result(target.name)

    monkeypatch.setattr(mineru_module, "MineruOnlineClient", _FakeOnlineClient)

    with pytest.raises(CustomException):
        _client(online_config=_online_config()).extract(source)
    assert calls == []


def test_extract_does_not_fall_back_when_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """兜底默认关闭：即使私有解析失败也不访问公网。"""
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    _failing_private_parser(monkeypatch, "parse_failed")
    client = _client(online_config=_online_config(enabled=False, api_token=""))

    with pytest.raises(CustomException) as excinfo:
        client.extract(source)
    assert excinfo.value.status_code == 502


def test_extract_combines_primary_and_fallback_errors_without_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """公网也失败时抛出合并 502，文案包含两边原因且不泄漏 token。"""
    import app.core.clients.mineru as mineru_module

    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4")
    _failing_private_parser(monkeypatch, "parse_failed")

    class _FailingOnlineClient:
        def __init__(self, config: MineruOnlineConfig) -> None:
            pass

        def extract(self, target: Path) -> MineruOnlineResult:
            raise MineruOnlineError("公网服务失败", reason="upstream")

    monkeypatch.setattr(mineru_module, "MineruOnlineClient", _FailingOnlineClient)

    with pytest.raises(CustomException) as excinfo:
        _client(online_config=_online_config()).extract(source)

    assert excinfo.value.status_code == 502
    assert "私有化 MinerU 解析失败" in excinfo.value.msg
    assert "公网 mineru.net 兜底失败" in excinfo.value.msg
    assert "test-token" not in excinfo.value.msg


def test_translate_error_marks_only_resource_or_transient_failures_eligible() -> None:
    """错误归因表：只有超时/不可达/解析类错误允许兜底。"""
    client = _client(online_config=_online_config())

    class _FakeSdkError(Exception):
        def __init__(self, code: str) -> None:
            super().__init__(code)
            self.code = code
            self.message = code

    assert client._translate_error(_FakeSdkError("parse_failed"), "a.pdf").fallback_eligible is True
    assert client._translate_error(TimeoutError("slow"), "a.pdf").fallback_eligible is True
    assert client._translate_error(_FakeSdkError("invalid_api_key"), "a.pdf").fallback_eligible is False
    assert (
        client._translate_error(_FakeSdkError("quality_tier_unavailable"), "a.pdf").fallback_eligible
        is False
    )


def test_install_mineru_parser_logs_private_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """启动装配按私有配置检查启用状态，不依赖公网 token 判断模式。"""
    from app.core.rag import mineru as mineru_parser_module
    from app.core.rag.parsers import registered_parser_names

    monkeypatch.setattr(settings, "MINERU_ENABLE", False)
    assert mineru_parser_module.install_mineru_parser() is None

    monkeypatch.setattr(settings, "MINERU_ENABLE", True)
    installed = mineru_parser_module.install_mineru_parser()

    assert installed is not None
    assert "mineru" in registered_parser_names()
