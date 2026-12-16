"""单通报告摘要（``report_summary``）与摘要填充（``apply_report_summary``）纯函数单测。

不连数据库、不连模型：模型调用面由替身接管，覆盖四件事：

1. 确定性降级文案非空、改进建议由未通过 / 缺失规则汇总；
2. 结构化调用成功时的字段归一化（逐单对齐、风险过滤、一致性只留 ticket 且
   ``source=ai``、输入只含任务自带材料）；
3. 模型异常 / 超时 / 结构非法 / 摘要为空时回落确定性模板；
4. ``apply_report_summary`` 纯计算：不修改原评定对象、知识一致性固定
   ``insufficient``、``assemble`` 重算结果一致。
"""

import asyncio
import copy
import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.agents import PURPOSE_QC_REPORT_SUMMARY, SceneAssets, build_profile
from app.modules.voice.qc_job import report_summary as report_summary_module
from app.modules.voice.qc_job.model import SCORING_POLICY_EXCLUDE_NOT_APPLICABLE
from app.modules.voice.qc_job.report_summary import (
    FALLBACK_TICKET_CONSISTENCY_SUMMARY,
    deterministic_report_summary,
    generate_report_summary,
)
from app.modules.voice.qc_job.rule_scoring import (
    KNOWLEDGE_CONSISTENCY_SUMMARY,
    RULE_RESULT_STATUS_MISSING,
    RULE_RESULT_STATUS_SCORED,
    ReportSummaryContent,
    apply_report_summary,
    assemble,
)
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot

CATALOG: list[dict[str, Any]] = [
    {"rule_id": "r-fixed", "category_id": "cat-a", "name": "固定规则", "max_score": 30},
    {"rule_id": "r-custom", "category_id": "cat-a", "name": "自主规则示例", "max_score": 30},
    {"rule_id": "r-ai", "category_id": "cat-a", "name": "AI自定义规则示例", "max_score": 40},
]
SNAPSHOT: dict[str, Any] = {
    "release_id": "101",
    "categories": [
        {
            "category_id": "cat-a",
            "name": "服务规范",
            "weight": 100,
            "pass_score": 70,
            "max_score": 100,
            "rules": CATALOG,
        }
    ],
    "rules": CATALOG,
}
RULE_RESULTS: list[dict[str, Any]] = [
    {
        "rule_id": "r-fixed",
        "category_id": "cat-a",
        "status": RULE_RESULT_STATUS_SCORED,
        "awarded_score": 30.0,
        "passed": True,
        "reason": "固定规则校验通过",
    },
    {
        "rule_id": "r-custom",
        "category_id": "cat-a",
        "status": RULE_RESULT_STATUS_SCORED,
        "awarded_score": 0.0,
        "passed": False,
        "reason": "工作记录不完整",
    },
    {
        "rule_id": "r-ai",
        "category_id": "cat-a",
        "status": RULE_RESULT_STATUS_MISSING,
        "awarded_score": 0.0,
        "passed": False,
        "reason": "缺少通话转写依据",
    },
]


def _job() -> VoiceQcJobSnapshot:
    """构造最简任务快照：单子单 + 录音 + 转写 + 服务规范分类。"""
    return VoiceQcJobSnapshot(
        job_id="job-1",
        batch_id="batch-1",
        result_id="result-1",
        interaction_id="IMS-1",
        call_id="call-1",
        bus_team_id=5,
        status="running",
        attempt=1,
        error_code=None,
        error_message=None,
        callback_url="https://gsi.example.com/callback",
        tickets=[
            {
                "ticket_id": "INC-1",
                "ticket_type": "Incident",
                "short_description": "VPN 连接异常",
                "assigned_to": "示例座席",
                "contact_type": "Phone",
                "is_primary": True,
            }
        ],
        interaction={
            "ticket_id": "IMS-1",
            "contact_type": "Phone",
            "assigned_id": "agent-demo",
            "short_description": "VPN 连接异常",
            "ticket_type": "Interaction",
        },
        assignment_context=[{"team_name": "示例团队"}],
        recording={
            "call_id": "call-1",
            "url": "https://storage.example.com/recording.mp3",
            "duration_sec": 60,
            "agent_name": "录音座席",
        },
        options={"language": "zh-CN"},
        transcript="通话转写内容",
        rule_release_id="101",
        rule_set_snapshot=SNAPSHOT,
        scoring_policy=SCORING_POLICY_EXCLUDE_NOT_APPLICABLE,
    )


def _assessment() -> Any:
    """用真实 ``assemble`` 生成评定产物，保证与流水线同一套装配口径。"""
    return assemble(
        _job(),
        copy.deepcopy(RULE_RESULTS),
        catalog=CATALOG,
        rule_snapshot=SNAPSHOT,
        release_id="101",
    )


def _assets() -> SceneAssets:
    """构造 qc-report-summary 场景资产（只用到模型档案用途）。"""
    return SceneAssets(
        key="qc-report-summary",
        purpose=PURPOSE_QC_REPORT_SUMMARY,
        graph=False,
        template=SimpleNamespace(name="qc-report-summary", version=1),
        profile=build_profile(PURPOSE_QC_REPORT_SUMMARY, key="default", model="default"),
        model_key="default",
    )


class _FakeStructuredModel:
    """结构化模型替身：记录调用消息并按预置结果返回 / 抛错 / 等待。"""

    def __init__(self, outcome: Any, calls: list[list[Any]]) -> None:
        self.outcome = outcome
        self.calls = calls

    async def ainvoke(self, messages: list[Any]) -> Any:
        """记录本次调用消息后按预置结果响应。"""
        self.calls.append(messages)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if callable(self.outcome):
            return await self.outcome(messages)
        return copy.deepcopy(self.outcome)


class _FakeChatModel:
    """对话模型替身：with_structured_output 返回结构化替身。"""

    def __init__(self, outcome: Any, calls: list[list[Any]]) -> None:
        self.outcome = outcome
        self.calls = calls

    def with_structured_output(self, schema: Any) -> _FakeStructuredModel:
        """绑定目标 schema 并返回单次调用替身。"""
        return _FakeStructuredModel(self.outcome, self.calls)


class _FakeLlmClient:
    """模型调用面替身：记录每次结构化调用入参。"""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[list[Any]] = []

    def chat_model(
        self, profile: Any, *, overrides: Any = None, check_verdict: bool = True
    ) -> _FakeChatModel:
        """忽略档案参数返回绑定预置结果的假模型。"""
        return _FakeChatModel(self.outcome, self.calls)


def test_deterministic_summary_is_non_empty_and_advice_lists_failed_and_missing_rules() -> None:
    """确定性降级：整单摘要非空，改进建议逐条列出未通过与缺少依据规则。"""
    job = _job()
    assessment = _assessment()

    content = deterministic_report_summary(job, assessment, catalog=CATALOG)

    assert content.ai_summary == "本通质检得分 30.0 分，等级为「较差」；共 1 个分类，其中 1 个未达标。"
    assert content.improvement_advice == (
        "未通过规则：自主规则示例：工作记录不完整；"
        "缺少依据规则：AI自定义规则示例：缺少通话转写依据"
    )
    assert content.ticket_summaries == (("INC-1", "VPN 连接异常"),)
    assert content.risks == ()
    assert content.consistency_checks == ()
    assert content.ticket_consistency == {
        "status": "insufficient",
        "summary": FALLBACK_TICKET_CONSISTENCY_SUMMARY,
    }


def test_deterministic_ticket_summary_falls_back_when_description_missing() -> None:
    """子单缺标题时确定性逐单摘要用固定占位文案，不产出空串。"""
    job = _job()
    job.tickets[0].pop("short_description")
    assessment = _assessment()

    content = deterministic_report_summary(job, assessment, catalog=CATALOG)

    assert content.ticket_summaries == (("INC-1", report_summary_module.DEFAULT_TICKET_SUMMARY),)


async def test_generate_report_summary_maps_draft_and_filters_non_ticket_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型成功：逐单按任务子单对齐、风险过滤空项、一致性只留 ticket 且强制 source=ai。"""
    job = _job()
    assessment = _assessment()
    client = _FakeLlmClient(
        {
            "ai_summary": " 问题已解决，用户确认恢复。 ",
            "improvement_advice": " 建议补充回访记录。 ",
            "related_tickets": [
                {"number": "INC-1", "ai_summary": " VPN 会话异常，重建后恢复。 "},
                {"number": "INC-NOT-EXIST", "ai_summary": "不存在的单号应被丢弃。"},
            ],
            "risks": [
                {"name": " 未记录复发情况 ", "type": " 记录规范 ", "level": "medium"},
                {"name": "", "type": "  ", "level": "low"},
            ],
            "ticket_consistency": {"status": "consistent", "summary": " 工单记录与通话一致 "},
            "consistency_checks": [
                {
                    "id": " check-ticket ",
                    "name": " 解决方案一致性 ",
                    "score": 91.234,
                    "result": " 一致 ",
                    "remark": " 解决方案与通话一致 ",
                    "scope": " ticket ",
                },
                {
                    "id": "check-knowledge",
                    "name": "知识一致性",
                    "score": 80.0,
                    "result": "不一致",
                    "remark": "不应保留",
                    "scope": "knowledge",
                },
            ],
        }
    )
    monkeypatch.setattr(report_summary_module, "get_llm_client", lambda: client)

    content = await generate_report_summary(
        job, assessment, _assets(), "报告摘要骨架", catalog=CATALOG
    )

    assert content.ai_summary == "问题已解决，用户确认恢复。"
    assert content.improvement_advice == "建议补充回访记录。"
    assert content.ticket_summaries == (("INC-1", "VPN 会话异常，重建后恢复。"),)
    assert content.risks == ({"name": "未记录复发情况", "type": "记录规范", "level": "medium"},)
    assert content.ticket_consistency == {
        "status": "consistent",
        "summary": "工单记录与通话一致",
    }
    assert content.consistency_checks == (
        {
            "id": "check-ticket",
            "name": "解决方案一致性",
            "score": 91.23,
            "result": "一致",
            "remark": "解决方案与通话一致",
            "scope": "ticket",
            "source": "ai",
        },
    )

    assert len(client.calls) == 1
    messages = client.calls[0]
    assert messages[0].content == "报告摘要骨架"
    payload = json.loads(messages[1].content)
    assert set(payload) == {
        "interaction",
        "tickets",
        "transcript",
        "recording",
        "rule_results",
        "scoring",
    }
    assert "url" not in payload["recording"], "录音输入只带元信息，不带下载地址"
    assert payload["rule_results"][1]["name"] == "自主规则示例"
    assert "evidence" not in payload["rule_results"][1]
    assert payload["scoring"]["total_score"] == 30.0


async def test_generate_report_summary_keeps_deterministic_ticket_summary_when_draft_omits_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型漏掉某张子单时该单回落确定性逐单摘要，不输出空摘要。"""
    job = _job()
    assessment = _assessment()
    client = _FakeLlmClient(
        {
            "ai_summary": "整单摘要",
            "ticket_consistency": {"status": "insufficient", "summary": ""},
        }
    )
    monkeypatch.setattr(report_summary_module, "get_llm_client", lambda: client)

    content = await generate_report_summary(
        job, assessment, _assets(), "报告摘要骨架", catalog=CATALOG
    )

    assert content.ai_summary == "整单摘要"
    assert content.ticket_summaries == (("INC-1", "VPN 连接异常"),)
    assert content.risks == ()
    assert content.consistency_checks == ()


async def _timeout_outcome(messages: list[Any]) -> Any:
    """慢响应替身：模拟模型超时。"""
    await asyncio.sleep(0.05)
    return {"ai_summary": "不应返回", "ticket_consistency": {"status": "consistent"}}


@pytest.mark.parametrize(
    "outcome",
    [
        RuntimeError("model down"),
        {"ai_summary": "缺少必填 ticket_consistency 的草稿"},
        {
            "ai_summary": "   ",
            "ticket_consistency": {"status": "consistent", "summary": "工单一致"},
        },
        _timeout_outcome,
    ],
    ids=["model_error", "invalid_shape", "blank_summary", "timeout"],
)
async def test_generate_report_summary_degrades_on_failure(
    monkeypatch: pytest.MonkeyPatch, outcome: Any
) -> None:
    """模型异常 / 结构非法 / 摘要为空 / 超时：一律降级确定性模板，不抛异常。"""
    job = _job()
    assessment = _assessment()
    client = _FakeLlmClient(outcome)
    monkeypatch.setattr(report_summary_module, "get_llm_client", lambda: client)
    if outcome is _timeout_outcome:
        monkeypatch.setattr(report_summary_module, "purpose_timeout", lambda purpose: 0.001)

    content = await generate_report_summary(
        job, assessment, _assets(), "报告摘要骨架", catalog=CATALOG
    )

    assert content == deterministic_report_summary(job, assessment, catalog=CATALOG)


def test_apply_report_summary_is_pure_and_forces_knowledge_insufficient() -> None:
    """纯函数填充：不改原对象、知识一致性固定 insufficient、无 knowledge 范围条目、重算一致。"""
    assessment = _assessment()
    original_summary = copy.deepcopy(assessment.summary)
    original_report = copy.deepcopy(assessment.report)
    content = ReportSummaryContent(
        ai_summary="整单摘要",
        improvement_advice="改进建议",
        ticket_summaries=(("INC-1", "逐单摘要"),),
        risks=({"name": "风险A", "type": "服务", "level": "high"},),
        ticket_consistency={"status": "inconsistent", "summary": "工单记录与通话不一致"},
        consistency_checks=(
            {
                "id": "c1",
                "name": "解决方案一致性",
                "score": 90.0,
                "result": "一致",
                "remark": "一致说明",
                "scope": "ticket",
            },
            {
                "id": "c2",
                "name": "知识一致性",
                "score": 80.0,
                "result": "不一致",
                "remark": "不应保留",
                "scope": "knowledge",
            },
        ),
    )

    filled = apply_report_summary(assessment, content)

    assert assessment.summary == original_summary
    assert assessment.report == original_report
    assert filled.summary["ai_summary"] == "整单摘要"
    assert filled.report["summary"] == filled.summary
    assert filled.report["improvement_advice"] == "改进建议"
    assert filled.report["related_tickets"][0]["ai_summary"] == "逐单摘要"
    assert filled.report["related_tickets"][0]["number"] == "INC-1"
    assert filled.report["related_tickets"][0]["detail"] == original_report["related_tickets"][0][
        "detail"
    ]

    scoring = filled.report["scoring"]
    assert scoring["knowledge_consistency"] == {
        "status": "insufficient",
        "summary": KNOWLEDGE_CONSISTENCY_SUMMARY,
    }
    assert scoring["ticket_consistency"] == {
        "status": "inconsistent",
        "summary": "工单记录与通话不一致",
    }
    assert scoring["risks"] == [{"name": "风险A", "type": "服务", "level": "high"}]
    assert filled.report["consistency_checks"] == [
        {
            "id": "c1",
            "name": "解决方案一致性",
            "score": 90.0,
            "result": "一致",
            "remark": "一致说明",
            "scope": "ticket",
            "source": "ai",
        }
    ]
    assert all(item["scope"] == "ticket" for item in filled.report["consistency_checks"])

    recomputed = _assessment()
    assert recomputed.report == original_report
    assert recomputed.total_score == 30.0
    assert recomputed.final_grade == "较差"
    refilled = apply_report_summary(recomputed, content)
    assert refilled.summary == filled.summary
    assert refilled.report == filled.report
