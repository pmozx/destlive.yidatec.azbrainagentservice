"""解析编排的接缝：快照恢复口径、步骤派发顺序、失败落成任务结果。

三件事都不需要数据库——它们只吃「台账快照字典」与「步骤表」，所以与
``test_parse_job.py`` / ``test_parse_job_admin.py`` 的端到端用例分开写。
"""

from typing import Any

from app.core.exceptions import CustomException
from app.modules.kb.parse_job import runner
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
            "page_map": [["首段", 1]],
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
    assert state.page_map == [("首段", 1)]
    assert state.warnings == ["解析告警", "切块告警"]
    assert state.chunks == [{"seq": 1, "content": "正文"}]
    assert state.pages == [{"page_no": 1}]
    assert state.artifacts == {"object_key": "k"}
    assert state.suggested == {"title": "标题"}
    assert state.suggested_doc_type == "SOP"
    assert state.preprocessed is None
    assert state.document is None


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
    assert state.page_map == []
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

    async def mark_running(self, job_id: str, *, attempt: int) -> None:
        """替身：任务行已由调用方建好。"""

    async def fail(
        self, job_id: str, *, error_code: str, error_message: str, attempt: int
    ) -> None:
        """记下失败落库的参数，供用例断言。"""
        self.failures.append(
            {"job_id": job_id, "error_code": error_code, "error_message": error_message}
        )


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
