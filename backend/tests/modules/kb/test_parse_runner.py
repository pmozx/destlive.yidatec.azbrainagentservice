"""解析编排的接缝：快照恢复口径、步骤派发顺序、失败落成任务结果。

三件事都不需要数据库——它们只吃「台账快照字典」与「步骤表」，所以与
``test_parse_job.py`` / ``test_parse_job_admin.py`` 的端到端用例分开写。
"""

import re
from types import SimpleNamespace
from typing import Any

import pytest

from app.config.setting import settings
from app.core.agents import PURPOSE_PARSE_FAQ, build_profile
from app.core.exceptions import CustomException
from app.core.rag.parsers import ParsedDocument, ParsedPage
from app.modules.kb.parse_job import faq_extract, runner
from app.modules.kb.parse_job.runner import ParseRequest, ParseState, run_parse_job
from app.modules.kb.parse_job.step import (
    PARSE_STEPS,
    STEP_ARTIFACTS,
    STEP_CHUNK,
    STEP_EXTRACT,
    STEP_FAQ,
    STEP_PAGES,
    STEP_PERSIST,
    STEP_PREPROCESS,
    STEP_PROGRESS,
    STEP_SUGGEST,
)

_DOCUMENT_STEPS = [
    STEP_PREPROCESS,
    STEP_EXTRACT,
    STEP_ARTIFACTS,
    STEP_CHUNK,
    STEP_PAGES,
    STEP_SUGGEST,
    STEP_PERSIST,
]
_FAQ_STEPS = [
    STEP_PREPROCESS,
    STEP_EXTRACT,
    STEP_ARTIFACTS,
    STEP_FAQ,
    STEP_PAGES,
    STEP_SUGGEST,
    STEP_PERSIST,
]


def _request(**overrides: Any) -> ParseRequest:
    """最小可用的执行请求；用例只覆盖自己关心的字段。"""
    fields: dict[str, Any] = {
        "job_id": "job-1",
        "file_name": "guide.md",
        "data": b"# title",
        "chunk_enabled": True,
        "resource_type": "document",
        "prompt_text": None,
        "model_key": None,
        "metadata": {},
        "language": "zh-CN",
        "failure_code": "PARSE_FAILED",
        "failure_message": "文档解析失败。",
    }
    fields.update(overrides)
    return ParseRequest(**fields)


def test_from_snapshots_restores_products_in_recorded_order() -> None:
    """产物按快照摊回字段，warnings 保持「解析在前、切块在后」的追加顺序。"""
    outputs = {
        STEP_EXTRACT: {
            "text": "正文",
            "page_count": 2,
            "warnings": ["解析告警"],
        },
        STEP_CHUNK: {
            "chunks": [{"seq": 1, "content": "正文"}],
            "warnings": ["切块告警"],
        },
        STEP_PAGES: {"pages": [{"page_no": 1}]},
        STEP_ARTIFACTS: {"artifacts": {"object_key": "k"}},
        STEP_SUGGEST: {"suggested": {"title": "标题"}, "doc_type": "SOP"},
    }

    state = ParseState.from_snapshots(_request(), outputs)

    assert state.text == "正文"
    assert state.page_count == 2
    assert state.warnings == ["解析告警", "切块告警"]
    assert state.chunks == [{"seq": 1, "content": "正文"}]
    assert state.pages == [{"page_no": 1}]
    assert state.artifacts == {"object_key": "k"}
    assert state.suggested == {"title": "标题"}
    assert state.suggested_doc_type == "SOP"
    assert state.preprocessed is None
    assert state.document is None


def test_from_snapshots_derives_page_count_from_legacy_page_map() -> None:
    """旧台账快照只有 page_map：续跑仍能还原总页数，不因快照升级失败。"""
    outputs = {
        STEP_EXTRACT: {
            "text": "旧正文",
            "page_map": [["首段", 0], ["次段", 1]],
        },
    }

    state = ParseState.from_snapshots(_request(), outputs)

    assert state.page_count == 2


def test_from_snapshots_reads_faq_snapshot_for_faq_jobs() -> None:
    """``faq`` 任务的切片快照在 ``faq`` 步，不能错读 ``chunk`` 步。"""
    outputs = {
        STEP_CHUNK: {"chunks": [{"seq": 1, "content": "文档切片"}]},
        STEP_FAQ: {"chunks": [{"seq": 1, "heading": "问题", "content": "答案"}]},
    }

    state = ParseState.from_snapshots(_request(resource_type="faq"), outputs)

    assert [item["content"] for item in state.chunks] == ["答案"]


def test_from_snapshots_defaults_when_nothing_was_recorded() -> None:
    """首次执行（空快照表）只留下请求本身带得进来的东西。"""
    state = ParseState.from_snapshots(_request(data=None), {})

    assert state.text == ""
    assert state.page_count == 0
    assert state.warnings == []
    assert state.chunks == []
    assert state.artifacts is None
    assert state.source is None


def test_from_snapshots_keeps_preprocess_snapshot_for_pages() -> None:
    """``preprocess`` 快照原文留给 pages 步取归一化 PDF 的对象键。"""
    outputs = {STEP_PREPROCESS: {"object_key": "parse-artifacts/job-1/normalized.pdf"}}

    state = ParseState.from_snapshots(_request(), outputs)

    assert (
        state.restored_preprocess["object_key"]
        == "parse-artifacts/job-1/normalized.pdf"
    )


class _NullJobService:
    """把任务行写入静默掉：这些用例只验派发，不碰数据库。"""

    def __init__(self) -> None:
        self.failures: list[dict[str, Any]] = []
        self.progress: list[int] = []

    async def mark_running(self, job_id: str, *, attempt: int) -> None:
        """替身：任务行已由调用方建好。"""

    async def update_progress(self, job_id: str, progress: int, *, attempt: int) -> None:
        """记下进度推进，供分段进度的用例断言。"""
        self.progress.append(progress)

    async def fail(
        self, job_id: str, *, error_code: str, error_message: str, attempt: int
    ) -> None:
        """记下失败落库的参数，供用例断言。"""
        self.failures.append(
            {"job_id": job_id, "error_code": error_code, "error_message": error_message}
        )


class _LedgerStepService:
    """步骤台账替身：按步骤名记下 ``finish`` 的明细与续跑快照，不碰数据库。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.outputs: dict[str, dict[str, Any]] = {}
        self._step = ""
        self._seq = 0

    async def last_output(self, job_id: str, *, step: str, attempt: int) -> dict[str, Any]:
        """替身：续跑快照由用例预置在 ``outputs`` 里。"""
        return dict(self.outputs.get(step) or {})

    async def start(
        self, *, job_id: str, attempt: int, step: str, detail: dict[str, Any] | None = None
    ) -> int:
        """每一步开一行，返回自增 id（内容用不上）。"""
        self._seq += 1
        self._step = step
        return self._seq

    async def finish(
        self,
        step_id: int,
        *,
        status: str = "succeeded",
        detail: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """按步骤名归档本步终态；同名步骤只留最后一次（单步用例足够）。"""
        self.rows[self._step] = {
            "status": status,
            "detail": detail,
            "output": output,
            "error_message": error_message,
        }


def _install_ledger(monkeypatch) -> _LedgerStepService:
    """装上步骤台账与任务服务替身，返回台账供断言。"""
    ledger = _LedgerStepService()
    monkeypatch.setattr(runner.pipeline, "STEP_SERVICE", ledger)
    monkeypatch.setattr(runner.pipeline, "PARSE_JOB_SERVICE", _NullJobService())
    return ledger


def _recorder(step: str, calls: list[str], failures: dict[str, BaseException]):
    """造一个只记名字的步骤替身；``failures`` 里点名的步骤会抛。"""

    async def run(state: ParseState) -> None:
        calls.append(step)
        if step in failures:
            raise failures[step]

    return run


async def _drive(
    monkeypatch,
    *,
    resource_type: str,
    start: int = 0,
    failures: dict[str, BaseException] | None = None,
) -> tuple[list[str], _NullJobService]:
    """用替身跑一遍 ``run_parse_job``，返回被调用的步骤名与任务服务的失败记录。"""
    calls: list[str] = []
    handlers = {step: _recorder(step, calls, failures or {}) for step in PARSE_STEPS}
    service = _NullJobService()

    async def resume(
        request: ParseRequest, steps: tuple[str, ...]
    ) -> tuple[int, dict[str, dict[str, Any]]]:
        return start, {}

    monkeypatch.setattr(runner, "_resume_point", resume)
    monkeypatch.setattr(runner, "_STEP_HANDLERS", handlers)
    monkeypatch.setattr(runner.pipeline, "PARSE_JOB_SERVICE", service)
    await run_parse_job(_request(resource_type=resource_type))
    return calls, service


async def test_dispatch_follows_parse_steps_order(monkeypatch) -> None:
    """派发按 ``PARSE_STEPS`` 的先后走：document 只有 chunk，faq 只有 faq。"""
    calls, _ = await _drive(monkeypatch, resource_type="document")
    assert calls == _DOCUMENT_STEPS

    calls, _ = await _drive(monkeypatch, resource_type="faq")
    assert calls == _FAQ_STEPS


async def test_dispatch_starts_at_resume_point(monkeypatch) -> None:
    """续跑从起点下标开始，只跑 ``steps[index:]``——不能按集合乱序跑。"""
    calls, _ = await _drive(monkeypatch, resource_type="document", start=3)

    assert calls == [STEP_CHUNK, STEP_PAGES, STEP_SUGGEST, STEP_PERSIST]


async def test_business_failure_becomes_task_result(monkeypatch) -> None:
    """步骤抛业务异常也不出后台任务：落成任务失败，后续步骤不再跑。"""
    calls, service = await _drive(
        monkeypatch,
        resource_type="document",
        failures={STEP_EXTRACT: CustomException(msg="解析器不可用。", status_code=500)},
    )

    assert calls == [STEP_PREPROCESS, STEP_EXTRACT]
    assert service.failures == [
        {
            "job_id": "job-1",
            "error_code": "PARSE_FAILED",
            "error_message": "解析器不可用。",
        }
    ]


async def test_unexpected_failure_uses_caller_message(monkeypatch) -> None:
    """非业务异常用调用方给的兜底话术——领域层不预设文案。"""
    _, service = await _drive(
        monkeypatch,
        resource_type="document",
        failures={STEP_PAGES: RuntimeError("boom")},
    )

    assert service.failures == [
        {
            "job_id": "job-1",
            "error_code": "PARSE_FAILED",
            "error_message": "文档解析失败。",
        }
    ]


def _parsed_document(text: str, pages: list[ParsedPage] | None = None) -> ParsedDocument:
    """造一份解析结果：带正文、规范分页与足够短的 meta，够 extract 步用。"""
    resolved_pages = list(pages or [])
    return ParsedDocument(
        text=text,
        source="guide.pdf",
        suffix=".pdf",
        meta={"parser": "mineru", "pages": len(resolved_pages)},
        pages=resolved_pages,
    )


def _stub_parse(monkeypatch, document: ParsedDocument) -> None:
    """把 ``parse_and_chunk`` 换成只回文档的替身：extract 步只需要 document。"""

    async def fake_parse(path: Any, *, data: bytes) -> SimpleNamespace:
        return SimpleNamespace(document=document, chunks=[])

    monkeypatch.setattr(runner.pipeline, "parse_and_chunk", fake_parse)


async def test_extract_marks_pages_in_body_before_chunking(monkeypatch) -> None:
    """解析步把页标记写进正文快照：续跑只重切片时页码也能读出来。"""
    document = _parsed_document(
        "# 标题\n\n第一页的正文段落，足够长。\n\n第二页的正文段落，同样足够长。",
        [
            ParsedPage(page_no=1, markdown="# 标题\n\n第一页的正文段落，足够长。"),
            ParsedPage(page_no=2, markdown="第二页的正文段落，同样足够长。"),
        ],
    )
    _stub_parse(monkeypatch, document)
    ledger = _install_ledger(monkeypatch)
    state = ParseState(request=_request())
    state.source = b"%PDF-1.4"

    await runner._step_extract(state)

    assert "<<<PAGE 1>>>" in state.text and "<<<PAGE 2>>>" in state.text
    assert state.page_count == 2
    assert ledger.rows[STEP_EXTRACT]["output"]["text"] == state.text
    assert ledger.rows[STEP_EXTRACT]["output"]["page_count"] == 2
    assert state.warnings == []


async def test_extract_warns_when_document_has_no_pages(monkeypatch) -> None:
    """无版面块（txt/md/csv）不插标记，页码口径用一条告警说清。"""
    document = _parsed_document("纯文本正文段落，长度超过二十个字符。", [])
    _stub_parse(monkeypatch, document)
    _install_ledger(monkeypatch)
    state = ParseState(request=_request())
    state.source = b"plain text"

    await runner._step_extract(state)

    assert "<<<PAGE" not in state.text
    assert state.page_count == 0
    assert runner._NO_PAGINATION_WARNING in state.warnings


async def test_chunk_reads_pages_from_marked_body(monkeypatch) -> None:
    """切片步按带标记正文现切，投影出的页码来自标记，正文里不留标记。"""
    _install_ledger(monkeypatch)
    state = ParseState(request=_request(chunk_enabled=True))
    state.text = "<<<PAGE 4>>>\n第一段正文，长度够。\n\n第二段正文，长度也够。"

    await runner._step_chunk(state)

    assert state.chunks and all(row["page_from"] == 4 for row in state.chunks)
    assert all(row["page_to"] == row["page_from"] for row in state.chunks)
    assert all("<<<PAGE" not in row["content"] for row in state.chunks)


async def test_extract_fails_when_document_exceeds_the_page_limit(monkeypatch) -> None:
    """超页数：解析步直接失败并给出拆分提示，不产出一份被截断的结果。"""
    document = _parsed_document(
        "第一页正文足够长。\n\n第二页正文足够长。\n\n第三页正文足够长。",
        [
            ParsedPage(page_no=1, markdown="第一页正文足够长。"),
            ParsedPage(page_no=2, markdown="第二页正文足够长。"),
            ParsedPage(page_no=3, markdown="第三页正文足够长。"),
        ],
    )
    _stub_parse(monkeypatch, document)
    ledger = _install_ledger(monkeypatch)
    monkeypatch.setattr(settings, "PARSE_MAX_DOC_PAGES", 2)
    state = ParseState(request=_request())
    state.source = b"%PDF-1.4"

    with pytest.raises(CustomException) as exc_info:
        await runner._step_extract(state)

    assert "拆分为多个解析任务" in exc_info.value.msg
    assert ledger.rows[STEP_EXTRACT]["status"] == "failed"


async def test_extract_sanitizes_parser_failure_details(monkeypatch) -> None:
    """解析器 5xx 失败：对外只给通用重试提示，不把内部地址或密钥写进失败原因。"""
    ledger = _install_ledger(monkeypatch)

    async def _boom(*args: Any, **kwargs: Any) -> Any:
        raise CustomException(
            msg="MinerU 鉴权失败：MINERU_API_KEY 与 --api-key 不一致",
            status_code=503,
        )

    monkeypatch.setattr(runner.pipeline, "parse_and_chunk", _boom)
    state = ParseState(request=_request())
    state.source = b"%PDF-1.4"

    with pytest.raises(CustomException) as exc_info:
        await runner._step_extract(state)

    assert exc_info.value.msg == "文档解析服务暂不可用，请稍后重试。"
    assert "MINERU_API_KEY" not in exc_info.value.msg
    assert ledger.rows[STEP_EXTRACT]["status"] == "failed"


def _faq_scene(monkeypatch) -> None:
    """FAQ 场景替身：模板渲染与档案固定，只验编排不验提示词。"""
    assets = SimpleNamespace(
        template=SimpleNamespace(render=lambda overrides: "FAQ 骨架"),
        profile=build_profile(PURPOSE_PARSE_FAQ, key="default", model="default"),
        label="parse-faq_v2",
    )

    class _Runtime:
        async def scene(self, scene_key: str) -> Any:
            return assets

    monkeypatch.setattr(runner, "get_agent_runtime", lambda: _Runtime())


def _faq_document(pages: int = 3) -> str:
    """每页一块等长正文：预算设成一块大小，切出来就是一段一页。"""
    return "\n".join(
        f"<<<PAGE {page}>>>\n第{page}页正文" + "。" * 30 for page in range(1, pages + 1)
    )


def _faq_row(page: int) -> dict[str, Any]:
    """一条最简 FAQ 切片，页码取自页标记。"""
    return {
        "seq": 1,
        "heading": f"第{page}页的问题？",
        "content": "答案正文完整。",
        "source_type": "text",
        "page_from": page,
        "page_to": page,
    }


def _page_of(text: str) -> int:
    """从片段正文读出页标记，给桩回答编号。"""
    match = re.search(r"<<<PAGE (\d+)>>>", text)
    assert match, text
    return int(match.group(1))


async def test_faq_step_keeps_done_segments_when_a_later_segment_fails(monkeypatch) -> None:
    """分段抽取中途失败：任务失败，但已完成段必须写进续跑快照。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0)
    _faq_scene(monkeypatch)
    ledger = _install_ledger(monkeypatch)

    async def fake_build(text: str, **_kwargs: Any) -> tuple[list[dict[str, Any]], list[str]]:
        page = _page_of(text)
        if page == 2:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_faq_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    state = ParseState(request=_request(resource_type="faq", prompt_text="提取 FAQ"))
    state.text = _faq_document(3)

    with pytest.raises(CustomException):
        await runner._step_faq(state)

    row = ledger.rows[STEP_FAQ]
    assert row["status"] == "failed"
    assert "第 2/共 3 段失败" in row["error_message"]
    assert row["output"]["done_indexes"] == [0]
    assert [item["heading"] for item in row["output"]["segments"][0]["chunks"]] == [
        "第1页的问题？"
    ]


async def test_faq_step_resumes_from_the_snapshot_it_wrote(monkeypatch) -> None:
    """失败写下的新形状快照原样带回：第二次只调缺段，产物按段号合并编号。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    monkeypatch.setattr(faq_extract, "RETRY_BACKOFF", 0)
    _faq_scene(monkeypatch)
    ledger = _install_ledger(monkeypatch)
    called: list[int] = []

    async def flaky_build(
        text: str, **_kwargs: Any
    ) -> tuple[list[dict[str, Any]], list[str]]:
        page = _page_of(text)
        called.append(page)
        if page == 2:
            raise CustomException(msg="上游抖动。", status_code=502)
        return [_faq_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", flaky_build)
    state = ParseState(request=_request(resource_type="faq", prompt_text="提取 FAQ"))
    state.text = _faq_document(3)

    with pytest.raises(CustomException):
        await runner._step_faq(state)
    snapshot = ledger.rows[STEP_FAQ]["output"]

    async def ok_build(text: str, **_kwargs: Any) -> tuple[list[dict[str, Any]], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_faq_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", ok_build)
    resumed = ParseState(request=_request(resource_type="faq", prompt_text="提取 FAQ"))
    resumed.text = _faq_document(3)
    resumed.faq_resume = snapshot

    await runner._step_faq(resumed)

    # 第 1 段没重跑；第 2 段的首次 + 两次重试都失败，重跑只补第 2、3 段
    assert called == [1, 2, 2, 2, 2, 3]
    assert [item["heading"] for item in resumed.chunks] == [
        "第1页的问题？",
        "第2页的问题？",
        "第3页的问题？",
    ]
    assert [item["seq"] for item in resumed.chunks] == [1, 2, 3]


async def test_faq_step_extracts_only_missing_segments_on_resume(monkeypatch) -> None:
    """旧形状快照（连续段数）也能续跑：已完成段不再调模型，合并后仍按序编号。"""
    monkeypatch.setattr(settings, "PARSE_FAQ_MAX_CHARS", 60)
    monkeypatch.setattr(settings, "PARSE_FAQ_CONCURRENCY", 1)
    _faq_scene(monkeypatch)
    ledger = _install_ledger(monkeypatch)
    called: list[int] = []

    async def fake_build(text: str, **_kwargs: Any) -> tuple[list[dict[str, Any]], list[str]]:
        page = _page_of(text)
        called.append(page)
        return [_faq_row(page)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    state = ParseState(request=_request(resource_type="faq", prompt_text="提取 FAQ"))
    state.text = _faq_document(3)
    state.faq_resume = {
        "chunks": [_faq_row(1)],
        "warnings": ["上一轮的告警"],
        "done_segments": 1,
    }

    await runner._step_faq(state)

    assert called == [2, 3]
    assert [item["heading"] for item in state.chunks] == [
        "第1页的问题？",
        "第2页的问题？",
        "第3页的问题？",
    ]
    assert [item["seq"] for item in state.chunks] == [1, 2, 3]
    assert "上一轮的告警" in state.warnings
    assert ledger.rows[STEP_FAQ]["output"]["chunks"] == state.chunks


async def test_faq_step_passes_page_count_as_pages_not_layout_blocks(monkeypatch) -> None:
    """页号上界是页数（``max(页号)+1``），不是版面块数：一页多块时块数远多于页数。"""
    seen: list[dict[str, Any]] = []
    assets = SimpleNamespace(
        template=SimpleNamespace(render=lambda overrides: seen.append(dict(overrides)) or "FAQ 骨架"),
        profile=build_profile(PURPOSE_PARSE_FAQ, key="default", model="default"),
        label="parse-faq_v2",
    )

    class _Runtime:
        async def scene(self, scene_key: str) -> Any:
            return assets

    monkeypatch.setattr(runner, "get_agent_runtime", lambda: _Runtime())
    _install_ledger(monkeypatch)

    async def fake_build(text: str, **_kwargs: Any) -> tuple[list[dict[str, Any]], list[str]]:
        return [_faq_row(1)], []

    monkeypatch.setattr(faq_extract.faq_answer, "build_faq_chunks", fake_build)
    state = ParseState(request=_request(resource_type="faq", prompt_text="提取 FAQ"))
    state.text = _faq_document(2)
    state.page_count = 2

    await runner._step_faq(state)

    assert seen[0]["page_count"] == 2


async def test_segment_progress_interpolates_between_artifacts_and_faq(monkeypatch) -> None:
    """分段进度落在 artifacts..faq 之间：长文档抽取期间页面不能一直不动。"""
    service = _NullJobService()
    monkeypatch.setattr(runner.pipeline, "PARSE_JOB_SERVICE", service)
    floor = STEP_PROGRESS[STEP_ARTIFACTS]
    ceiling = STEP_PROGRESS[STEP_FAQ]

    await runner._segment_progress(_request(attempt=2), 1, 4)
    await runner._segment_progress(_request(attempt=2), 4, 4)

    assert service.progress == [floor + (ceiling - floor) // 4, ceiling]


async def test_run_parse_job_loads_faq_resume_only_from_a_faq_resume_point(monkeypatch) -> None:
    """从 FAQ 续跑才带回已完成段；从更早步骤重跑不带（正文可能已经变了）。"""
    snapshots: list[dict[str, Any]] = []

    async def handler(state: ParseState) -> None:
        snapshots.append(dict(state.faq_resume))

    async def resume_at_faq(
        request: ParseRequest, steps: tuple[str, ...]
    ) -> tuple[int, dict[str, dict[str, Any]]]:
        return steps.index(STEP_FAQ), {}

    async def resume_at_pages(
        request: ParseRequest, steps: tuple[str, ...]
    ) -> tuple[int, dict[str, dict[str, Any]]]:
        return steps.index(STEP_PAGES), {}

    ledger = _LedgerStepService()
    ledger.outputs[STEP_FAQ] = {"chunks": [_faq_row(1)], "done_segments": 1}
    monkeypatch.setattr(runner, "_STEP_HANDLERS", {step: handler for step in PARSE_STEPS})
    monkeypatch.setattr(runner.pipeline, "STEP_SERVICE", ledger)
    monkeypatch.setattr(runner.pipeline, "PARSE_JOB_SERVICE", _NullJobService())

    monkeypatch.setattr(runner, "_resume_point", resume_at_faq)
    await run_parse_job(_request(resource_type="faq"))
    assert snapshots[0] == {"chunks": [_faq_row(1)], "done_segments": 1}

    snapshots.clear()
    monkeypatch.setattr(runner, "_resume_point", resume_at_pages)
    await run_parse_job(_request(resource_type="faq"))
    assert snapshots[0] == {}
