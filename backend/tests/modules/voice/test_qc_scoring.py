"""规则评分与报告装配（``rule_scoring``）纯函数单测。

覆盖两条计分口径（缺省旧口径与 ``exclude_not_applicable_v1``）的分母 / 权重差异、
无有效评分（Q-34）的整单口径、无子单（Q-27）的 summary / Report 形状，
以及 ``round_score`` / ``primary_ticket`` / ``is_not_scored`` 三个共享 helper。
"""

from typing import Any

from app.modules.voice.qc_job.model import SCORING_POLICY_EXCLUDE_NOT_APPLICABLE
from app.modules.voice.qc_job.rule_scoring import (
    CATEGORY_REASON_ALL_MISSING,
    CATEGORY_REASON_ALL_NOT_APPLICABLE,
    CATEGORY_REASON_ALL_PASSED,
    CATEGORY_REASON_PARTIAL,
    CATEGORY_REASON_RULE_FAILED,
    FINAL_GRADE_AVERAGE,
    FINAL_GRADE_EXCELLENT,
    FINAL_GRADE_NOT_SCORED,
    FINAL_GRADE_POOR,
    RULE_RESULT_STATUS_MISSING,
    RULE_RESULT_STATUS_NOT_APPLICABLE,
    RULE_RESULT_STATUS_SCORED,
    assemble,
    is_not_scored,
    primary_ticket,
    round_score,
)
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot
from app.modules.voice.qc_result.model import (
    VOICE_QC_RESULT_NOT_SCORED,
    VOICE_QC_RESULT_SCORED,
    VOICE_QC_SCORING_NOT_SCORED,
    VOICE_QC_SCORING_SCORED,
)

PRIMARY_TICKET: dict[str, Any] = {
    "ticket_id": "INC-1",
    "ticket_type": "Incident",
    "short_description": "VPN 连接异常",
    "assigned_to": "示例座席",
    "contact_type": "Phone",
    "is_primary": True,
}

INTERACTION: dict[str, Any] = {
    "ticket_id": "IMS-1",
    "contact_type": "Phone",
    "assigned_id": "agent-demo",
    "short_description": "VPN 连接异常",
    "ticket_type": "Interaction",
}


def _job(**overrides: Any) -> VoiceQcJobSnapshot:
    """构造最简任务快照：默认单子单 + 录音 + 团队上下文，可覆盖任意字段。"""
    values: dict[str, Any] = {
        "job_id": "job-1",
        "batch_id": "batch-1",
        "result_id": "result-1",
        "interaction_id": "IMS-1",
        "call_id": "call-1",
        "bus_team_id": 5,
        "status": "running",
        "attempt": 1,
        "error_code": None,
        "error_message": None,
        "callback_url": "https://gsi.example.com/callback",
        "tickets": [dict(PRIMARY_TICKET)],
        "interaction": dict(INTERACTION),
        "assignment_context": [{"team_name": "示例团队"}],
        "recording": {
            "call_id": "call-1",
            "url": "https://storage.example.com/recording.mp3",
            "duration_sec": 60,
            "agent_name": "录音座席",
        },
        "options": {"language": "zh-CN"},
        "transcript": None,
        "rule_release_id": "101",
        "rule_set_snapshot": None,
        "scoring_policy": SCORING_POLICY_EXCLUDE_NOT_APPLICABLE,
    }
    values.update(overrides)
    return VoiceQcJobSnapshot(**values)


def _rule(rule_id: str, max_score: float, category_id: str = "cat-a") -> dict[str, Any]:
    """构造目录里的一条规则（只保留评分用到的字段）。"""
    return {
        "rule_id": rule_id,
        "category_id": category_id,
        "name": rule_id,
        "max_score": max_score,
    }


def _result(
    rule_id: str,
    status: str,
    *,
    awarded: float | None = None,
    passed: bool | None = None,
    category_id: str = "cat-a",
) -> dict[str, Any]:
    """构造一条规则的三态判定结果（RuleResult 形状的最小子集）。"""
    return {
        "rule_id": rule_id,
        "category_id": category_id,
        "status": status,
        "awarded_score": awarded,
        "passed": passed,
    }


def _category(
    category_id: str,
    *,
    weight: float,
    name: str = "",
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构造冻结快照里的分类项；``rules`` 为 None 时不带自带规则（走目录回填）。"""
    item: dict[str, Any] = {
        "category_id": category_id,
        "name": name,
        "weight": weight,
        "pass_score": 70,
        "max_score": 100,
    }
    if rules is not None:
        item["rules"] = rules
    return item


def _snapshot(
    categories: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    release_id: str = "101",
) -> dict[str, Any]:
    """构造冻结快照：分类 + 平铺规则（runner 选版后的 ``rule_set_snapshot`` 形状）。"""
    return {"release_id": release_id, "categories": categories, "rules": rules}


def test_round_score_uses_half_up_decimal_rounding() -> None:
    """1.005 这类二进制浮点盲区按 Decimal ROUND_HALF_UP 进位到 1.01，不是 1.00。"""
    assert round_score(1.005) == 1.01
    assert round_score(66.664) == 66.66
    assert round_score(66.665) == 66.67
    assert round_score(80.0) == 80.0


def test_is_not_scored_matches_status_or_grade() -> None:
    """计分态 not_scored 或旧 payload 等级文案命中都算无有效评分。"""
    assert is_not_scored(VOICE_QC_SCORING_NOT_SCORED, "") is True
    assert is_not_scored("scored", FINAL_GRADE_NOT_SCORED) is True
    assert is_not_scored("scored", FINAL_GRADE_EXCELLENT) is False
    assert is_not_scored(None, None) is False


def test_primary_ticket_prefers_primary_then_first_usable() -> None:
    """主子单优先 ``is_primary=True``，其次首条可用子单；无子单返回 None。"""
    first = {"ticket_id": "INC-1"}
    primary = {"ticket_id": "INC-2", "is_primary": True}
    assert primary_ticket([first, primary]) == primary
    assert primary_ticket([first, {"ticket_id": "INC-3"}]) == first
    assert primary_ticket(["not-a-dict", first]) == first
    assert primary_ticket([]) is None


def test_assemble_old_policy_counts_not_applicable_in_denominator() -> None:
    """缺省旧口径：不适用规则照记 0 入分类分母、整分类不适用不归一化权重。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50), _rule("r-3", 100, "cat-b")]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
        _result("r-2", RULE_RESULT_STATUS_NOT_APPLICABLE),
        _result("r-3", RULE_RESULT_STATUS_SCORED, awarded=80, passed=True, category_id="cat-b"),
    ]
    snapshot = _snapshot(
        [
            _category("cat-a", weight=60, name="服务规范", rules=rules[:2]),
            _category("cat-b", weight=40, name="问题解决", rules=rules[2:]),
        ],
        rules,
    )
    assessment = assemble(
        _job(scoring_policy=None),
        results,
        catalog=rules,
        rule_snapshot=snapshot,
        release_id="101",
    )

    assert assessment.category_results[0] == {
        "category_id": "cat-a",
        "score": 50.0,
        "passed": False,
        "reason": CATEGORY_REASON_PARTIAL,
        "status": RULE_RESULT_STATUS_SCORED,
    }
    assert assessment.category_results[1]["score"] == 80.0
    assert assessment.total_score == 62.0
    assert assessment.final_grade == FINAL_GRADE_POOR
    assert assessment.scoring_status == VOICE_QC_SCORING_SCORED
    assert assessment.result_status == VOICE_QC_RESULT_SCORED
    assert assessment.dimension_scores == {"服务规范": 50.0, "问题解决": 80.0}


def test_assemble_exclude_not_applicable_normalizes_weights() -> None:
    """``exclude_not_applicable_v1``：不适用规则不计入分类分母，剩余有效分类按权重归一化。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50), _rule("r-3", 100, "cat-b")]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
        _result("r-2", RULE_RESULT_STATUS_NOT_APPLICABLE),
        _result("r-3", RULE_RESULT_STATUS_SCORED, awarded=80, passed=True, category_id="cat-b"),
    ]
    snapshot = _snapshot(
        [
            _category("cat-a", weight=60, name="服务规范", rules=rules[:2]),
            _category("cat-b", weight=40, name="问题解决", rules=rules[2:]),
        ],
        rules,
    )
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.category_results[0] == {
        "category_id": "cat-a",
        "score": 100.0,
        "passed": True,
        "reason": CATEGORY_REASON_PARTIAL,
        "status": RULE_RESULT_STATUS_SCORED,
    }
    assert assessment.total_score == 92.0
    assert assessment.final_grade == FINAL_GRADE_EXCELLENT


def test_assemble_exclude_not_applicable_drops_fully_not_applicable_category() -> None:
    """整分类全不适用：分类分与 passed 为 null，总分只按剩余有效分类权重归一。"""
    rules = [_rule("r-1", 100), _rule("r-2", 100, "cat-b")]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=100, passed=True),
        _result("r-2", RULE_RESULT_STATUS_NOT_APPLICABLE, category_id="cat-b"),
    ]
    snapshot = _snapshot(
        [
            _category("cat-a", weight=60, name="服务规范", rules=rules[:1]),
            _category("cat-b", weight=40, name="问题解决", rules=rules[1:]),
        ],
        rules,
    )
    excluded = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")
    legacy = assemble(
        _job(scoring_policy="legacy"),
        results,
        catalog=rules,
        rule_snapshot=snapshot,
        release_id="101",
    )

    assert excluded.category_results[1] == {
        "category_id": "cat-b",
        "score": None,
        "passed": None,
        "reason": CATEGORY_REASON_ALL_NOT_APPLICABLE,
        "status": RULE_RESULT_STATUS_NOT_APPLICABLE,
    }
    assert excluded.total_score == 100.0
    assert excluded.final_grade == FINAL_GRADE_EXCELLENT
    assert excluded.dimension_scores == {"服务规范": 100.0}
    assert legacy.total_score == 60.0
    assert legacy.final_grade == FINAL_GRADE_POOR


def test_assemble_all_not_applicable_returns_not_scored() -> None:
    """所有分类都不适用时整单记无有效评分（Q-34）：总分 null、等级固定文案。"""
    rules = [_rule("r-1", 100)]
    results = [_result("r-1", RULE_RESULT_STATUS_NOT_APPLICABLE)]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.total_score is None
    assert assessment.scoring_status == VOICE_QC_SCORING_NOT_SCORED
    assert assessment.result_status == VOICE_QC_RESULT_NOT_SCORED
    assert assessment.final_grade == FINAL_GRADE_NOT_SCORED
    assert assessment.dimension_scores == {}
    assert assessment.summary["total_score"] is None
    assert assessment.summary["final_grade"] == FINAL_GRADE_NOT_SCORED
    assert assessment.report["scoring"]["status"] == VOICE_QC_SCORING_NOT_SCORED
    assert assessment.report["scoring"]["total_score"] is None
    assert assessment.report["scoring"]["ai_score"] is None
    assert assessment.report["scoring"]["final_grade"] == FINAL_GRADE_NOT_SCORED


def test_assemble_missing_rules_count_zero_in_denominator() -> None:
    """missing 规则记 0 分并留在分母里；整分类全 missing 仍出 0 分，不落 not_scored。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50), _rule("r-3", 100, "cat-b")]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
        _result("r-2", RULE_RESULT_STATUS_MISSING, awarded=0, passed=False),
        _result("r-3", RULE_RESULT_STATUS_MISSING, awarded=0, passed=False, category_id="cat-b"),
    ]
    snapshot = _snapshot(
        [
            _category("cat-a", weight=60, name="服务规范", rules=rules[:2]),
            _category("cat-b", weight=40, name="问题解决", rules=rules[2:]),
        ],
        rules,
    )
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.category_results[0]["score"] == 50.0
    assert assessment.category_results[0]["passed"] is False
    assert assessment.category_results[0]["reason"] == CATEGORY_REASON_PARTIAL
    assert assessment.category_results[1] == {
        "category_id": "cat-b",
        "score": 0.0,
        "passed": False,
        "reason": CATEGORY_REASON_ALL_MISSING,
        "status": RULE_RESULT_STATUS_MISSING,
    }
    assert assessment.total_score == 30.0
    assert assessment.final_grade == FINAL_GRADE_POOR
    assert assessment.scoring_status == VOICE_QC_SCORING_SCORED


def test_assemble_marks_rule_failed_when_any_scored_rule_failed() -> None:
    """分类里只要有一条 scored 规则 passed=False，理由记「部分规则未通过」。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50)]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=40, passed=False),
        _result("r-2", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
    ]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.category_results[0]["score"] == 90.0
    assert assessment.category_results[0]["reason"] == CATEGORY_REASON_RULE_FAILED
    assert assessment.category_results[0]["status"] == RULE_RESULT_STATUS_SCORED


def test_assemble_marks_all_passed_when_every_rule_scored_and_passed() -> None:
    """分类下每条规则都 scored 且 passed 时，理由记「规则整体执行较好」。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50)]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=45, passed=True),
        _result("r-2", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
    ]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.category_results[0] == {
        "category_id": "cat-a",
        "score": 95.0,
        "passed": True,
        "reason": CATEGORY_REASON_ALL_PASSED,
        "status": RULE_RESULT_STATUS_SCORED,
    }


def test_assemble_grade_thresholds_boundary() -> None:
    """等级阈值：90 及以上优秀、70–90 一般、70 以下较差（边界含等号）。"""
    rules = [_rule("r-1", 100)]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    cases = (
        (90.0, FINAL_GRADE_EXCELLENT),
        (89.99, FINAL_GRADE_AVERAGE),
        (70.0, FINAL_GRADE_AVERAGE),
        (69.99, FINAL_GRADE_POOR),
    )
    for awarded, expected_grade in cases:
        results = [_result("r-1", RULE_RESULT_STATUS_SCORED, awarded=awarded, passed=awarded >= 70)]
        assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")
        assert assessment.total_score == awarded
        assert assessment.final_grade == expected_grade


def test_assemble_summary_and_report_with_ticket() -> None:
    """有子单时 summary 带 work_order_ticket，报告按主子单构造 work_order 与 related_tickets。"""
    rules = [_rule("r-1", 100)]
    results = [_result("r-1", RULE_RESULT_STATUS_SCORED, awarded=88.5, passed=True)]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")
    summary = assessment.summary
    report = assessment.report

    assert summary["work_order_ticket"] == "INC-1"
    # 座席显示名：工单 assigned_to 优先于 recording.agent_name
    assert summary["agent_name"] == "示例座席"
    assert summary["team_name"] == "示例团队"
    assert summary["channel"] == "Phone"
    assert summary["ticket_type"] == "Incident"
    assert summary["short_description"] == "VPN 连接异常"
    assert summary["interaction_id"] == "IMS-1"
    assert summary["total_score"] == 88.5
    assert summary["final_grade"] == FINAL_GRADE_AVERAGE

    assert report["schema_version"] == "4.0"
    assert report["result_id"] == "result-1"
    assert report["job_id"] == "job-1"
    assert report["batch_id"] == "batch-1"
    assert report["interaction_id"] == "IMS-1"
    assert report["call_id"] == "call-1"
    assert report["status"] == "completed"
    assert report["rule_release_id"] == "101"
    assert report["scoring"]["total_score"] == 88.5
    assert report["scoring"]["ai_score"] == 88.5
    assert report["scoring"]["final_grade"] == FINAL_GRADE_AVERAGE
    assert report["scoring"]["dimension_scores"] == {"服务规范": 88.5}
    assert report["rule_results"] == results
    assert report["category_results"] == assessment.category_results
    assert report["work_order"]["external_ticket_id"] == "INC-1"
    assert report["work_order"]["agent_name"] == "示例座席"
    assert report["work_order"]["channel"] == "Phone"
    assert report["work_order_detail"] == {
        "interaction": dict(INTERACTION),
        "primary_ticket": dict(PRIMARY_TICKET),
    }
    assert report["related_tickets"] == [
        {
            "number": "INC-1",
            "short_description": "VPN 连接异常",
            "ai_summary": "",
            "detail": dict(PRIMARY_TICKET),
        }
    ]
    assert report["recording"]["id"] == "call-1"
    assert report["recording"]["duration_seconds"] == 60
    assert report["call_record"]["agent_name"] == "示例座席"
    assert report["call_record"]["external_call_id"] == "call-1"


def test_assemble_summary_and_report_without_ticket_q27() -> None:
    """无子单（Q-27）：summary 省略 work_order_ticket，work_order 按 interaction 构造。"""
    rules = [_rule("r-1", 100)]
    results = [_result("r-1", RULE_RESULT_STATUS_SCORED, awarded=75, passed=True)]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范", rules=rules)], rules)
    job = _job(tickets=[], recording=None)
    assessment = assemble(job, results, catalog=rules, rule_snapshot=snapshot, release_id="101")
    summary = assessment.summary
    report = assessment.report

    assert "work_order_ticket" not in summary
    # 无子单且无录音时，座席名回落 interaction.assigned_id
    assert summary["agent_name"] == "agent-demo"
    assert summary["ticket_type"] == "Interaction"
    assert summary["short_description"] == "VPN 连接异常"
    assert report["work_order"] == {
        **INTERACTION,
        "external_ticket_id": "IMS-1",
        "agent_name": "agent-demo",
        "channel": "Phone",
    }
    assert report["work_order_detail"] == {"interaction": dict(INTERACTION)}
    assert report["related_tickets"] == []
    assert report["recording"] == {}
    assert report["call_record"] == {
        "external_call_id": "call-1",
        "agent_name": "agent-demo",
        "channel": "Phone",
        "duration_seconds": 0,
    }


def test_assemble_groups_categories_from_catalog_when_snapshot_missing() -> None:
    """冻结快照缺 categories 时按目录 category_id 兜底分组，权重均分且维度名回落 category_id。"""
    rules = [_rule("r-1", 100, "cat-a"), _rule("r-2", 100, "cat-b"), _rule("r-3", 100, "cat-c")]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=100, passed=True, category_id="cat-a"),
        _result("r-2", RULE_RESULT_STATUS_SCORED, awarded=80, passed=True, category_id="cat-b"),
        _result("r-3", RULE_RESULT_STATUS_SCORED, awarded=60, passed=False, category_id="cat-c"),
    ]
    assessment = assemble(
        _job(),
        results,
        catalog=rules,
        rule_snapshot={"release_id": "101"},
        release_id="101",
    )

    assert [item["category_id"] for item in assessment.category_results] == ["cat-a", "cat-b", "cat-c"]
    assert assessment.dimension_scores == {"cat-a": 100.0, "cat-b": 80.0, "cat-c": 60.0}
    assert assessment.total_score == 79.8
    assert assessment.final_grade == FINAL_GRADE_AVERAGE


def test_assemble_falls_back_to_catalog_rules_when_category_has_none() -> None:
    """冻结分类没自带 rules 时按 category_id 从平铺目录回填。"""
    rules = [_rule("r-1", 50), _rule("r-2", 50)]
    results = [
        _result("r-1", RULE_RESULT_STATUS_SCORED, awarded=40, passed=True),
        _result("r-2", RULE_RESULT_STATUS_SCORED, awarded=50, passed=True),
    ]
    snapshot = _snapshot([_category("cat-a", weight=100, name="服务规范")], rules)
    assessment = assemble(_job(), results, catalog=rules, rule_snapshot=snapshot, release_id="101")

    assert assessment.category_results[0] == {
        "category_id": "cat-a",
        "score": 90.0,
        "passed": True,
        "reason": CATEGORY_REASON_ALL_PASSED,
        "status": RULE_RESULT_STATUS_SCORED,
    }
