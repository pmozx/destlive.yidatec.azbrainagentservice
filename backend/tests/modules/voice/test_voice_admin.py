"""语音质检管理台（``/api/v1/voice/*``）控制器层回归：报告、管理发现与复核申诉。

覆盖三块：

1. **单通报告**：团队 / 时间范围 / 等级筛选；详情按 Q-27（无子单只输出 interaction、
   ``external_ticket_id=interaction_id``）与 Q-34（无有效评分不计绩效、不显示 0 分）归一化；
2. **管理发现**：增改查、处理状态跟踪（resolved 写完成时间 / 重开清空）、证据引用回查
   报告 / 任务 / 结果 / 规则判定行；
3. **复核申诉**：服务端快照 original_value、新行记录覆写关系、决定人 ≠ 发起人、终态不可改。

除路由可见性外均打真实数据库（``@requires_db`` + ``ensure_tables``），测试数据用 uuid 前缀隔离并在
finally 清理。
"""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from sqlalchemy import delete, select

from app import create_app
from app.core.database import async_session_factory
from app.modules.voice.bootstrap import ensure_tables
from app.modules.voice.finding.model import VoiceFindingModel
from app.modules.voice.qc_callback_ledger.model import VoiceQcCallbackLedgerModel
from app.modules.voice.qc_job.model import VoiceQcJobModel
from app.modules.voice.qc_report.model import VoiceQcReportModel
from app.modules.voice.qc_result.model import VoiceQcResultModel
from app.modules.voice.review.model import VoiceReviewModel

from tests.support import call, requires_db

VOICE_ADMIN_PATHS: dict[str, set[str]] = {
    "/api/v1/voice/qc-reports/list": {"get"},
    "/api/v1/voice/qc-reports/detail/{report_id}": {"get"},
    "/api/v1/voice/callback-ledgers/list": {"get"},
    "/api/v1/voice/callback-ledgers/detail/{ledger_id}": {"get"},
    "/api/v1/voice/findings/list": {"get"},
    "/api/v1/voice/findings/detail/{finding_id}": {"get"},
    "/api/v1/voice/findings/create": {"post"},
    "/api/v1/voice/findings/update/{finding_id}": {"put"},
    "/api/v1/voice/reviews/list": {"get"},
    "/api/v1/voice/reviews/detail/{review_id}": {"get"},
    "/api/v1/voice/reviews/create": {"post"},
    "/api/v1/voice/reviews/update/{review_id}": {"put"},
}


def test_admin_routes_are_registered() -> None:
    """报告 / 发现 / 复核接口全部挂在 /api/v1/voice 下（不新建第二套管理面基座）。"""
    paths = create_app().openapi()["paths"]
    for path, methods in VOICE_ADMIN_PATHS.items():
        assert path in paths, f"缺少路由：{path}"
        assert methods <= set(paths[path]), f"{path} 的方法不全：{paths[path]}"
    assert all(path.startswith("/api/v1/voice/") for path in VOICE_ADMIN_PATHS)
    # 回调台账只读：全部台账路由只有 GET，不新增写操作
    callback_paths = {
        path: methods
        for path, methods in paths.items()
        if path.startswith("/api/v1/voice/callback-ledgers")
    }
    assert set(callback_paths) == {
        "/api/v1/voice/callback-ledgers/list",
        "/api/v1/voice/callback-ledgers/detail/{ledger_id}",
    }
    assert all(set(methods) == {"get"} for methods in callback_paths.values())


@requires_db
async def test_report_list_filters_and_detail_normalization() -> None:
    """单通报告：团队 / 时间 / 等级筛选，无子单按 Interaction 构造，无有效评分不计绩效。"""
    await ensure_tables()
    tag = uuid.uuid4().hex[:10]
    team_a = int(tag[:6], 16) % 1_000_000 + 10_000
    team_b = team_a + 1

    interaction_a, interaction_b, interaction_c = f"int-a-{tag}", f"int-b-{tag}", f"int-c-{tag}"
    report_a, report_b, report_c = f"report-a-{tag}", f"report-b-{tag}", f"report-c-{tag}"
    ticket_a = f"T-A-{tag}"

    payload_a: dict[str, Any] = {
        "summary": {
            "work_order_ticket": ticket_a,
            "agent_name": "座席甲",
            "team_name": "客服一组",
            "channel": "phone",
            "interaction_id": interaction_a,
            "total_score": 92.5,
            "final_grade": "优秀",
        },
        "scoring": {
            "knowledge_consistency": {"status": "insufficient", "summary": ""},
            "ticket_consistency": {"status": "consistent", "summary": ""},
            "total_score": 92.5,
            "ai_score": 92.5,
            "final_grade": "优秀",
            "status": "scored",
        },
        "work_order": {
            "ticket_id": ticket_a,
            "external_ticket_id": ticket_a,
            "agent_name": "座席甲",
            "channel": "phone",
        },
        "work_order_detail": {
            "interaction": {"ticket_id": interaction_a, "contact_type": "phone", "short_description": "咨询"},
            "primary_ticket": {"ticket_id": ticket_a, "short_description": "主工单"},
        },
        "related_tickets": [
            {"number": ticket_a, "short_description": "主工单", "ai_summary": "", "detail": {"ticket_id": ticket_a}}
        ],
    }
    # 无子单：故意省略 work_order 并带上过期的 work_order_ticket / related_tickets，证明服务端会按 Q-27 归一化
    payload_b: dict[str, Any] = {
        "summary": {
            "work_order_ticket": "STALE-SHOULD-NOT-LEAK",
            "agent_name": "座席乙",
            "team_name": "客服一组",
            "channel": "",
            "interaction_id": interaction_b,
            "total_score": 80.0,
            "final_grade": "一般",
        },
        "scoring": {
            "total_score": 80.0,
            "ai_score": 80.0,
            "final_grade": "一般",
            "status": "scored",
        },
        "work_order_detail": {
            "interaction": {"ticket_id": interaction_b, "contact_type": "chat", "short_description": "无子单咨询"}
        },
        "related_tickets": [{"number": "STALE-TICKET"}],
    }
    payload_c: dict[str, Any] = {
        "summary": {
            "agent_name": "座席丙",
            "team_name": "客服二组",
            "channel": "phone",
            "interaction_id": interaction_c,
            "total_score": None,
            "final_grade": "无有效评分",
        },
        "scoring": {
            "total_score": None,
            "ai_score": None,
            "final_grade": "无有效评分",
            "status": "not_scored",
        },
        "work_order_detail": {
            "interaction": {"ticket_id": interaction_c, "contact_type": "phone", "short_description": "全部不适用"}
        },
        "related_tickets": [],
    }

    async with async_session_factory() as session, session.begin():
        session.add_all(
            [
                VoiceQcReportModel(
                    job_id=f"job-a-{tag}",
                    report_id=report_a,
                    result_id=f"res-a-{tag}",
                    interaction_id=interaction_a,
                    bus_team_id=team_a,
                    payload=payload_a,
                    created_time=datetime(2026, 6, 1, 2, 0, tzinfo=UTC),  # 北京时间 2026-06-01 10:00
                ),
                VoiceQcReportModel(
                    job_id=f"job-b-{tag}",
                    report_id=report_b,
                    result_id=f"res-b-{tag}",
                    interaction_id=interaction_b,
                    bus_team_id=team_a,
                    payload=payload_b,
                    created_time=datetime(2026, 6, 2, 2, 0, tzinfo=UTC),  # 北京时间 2026-06-02 10:00
                ),
                VoiceQcReportModel(
                    job_id=f"job-c-{tag}",
                    report_id=report_c,
                    result_id=f"res-c-{tag}",
                    interaction_id=interaction_c,
                    bus_team_id=team_b,
                    payload=payload_c,
                    created_time=datetime(2026, 6, 3, 2, 0, tzinfo=UTC),
                ),
            ]
        )

    try:
        # ── 列表：团队筛选 + 默认按创建时间倒序 ─────────────────────────
        listed = await call("GET", f"/api/v1/voice/qc-reports/list?bus_team_id={team_a}&page_size=50")
        assert listed.status_code == 200
        page = listed.json()["data"]
        items = page["items"]
        assert [item["report_id"] for item in items] == [report_b, report_a]
        assert "payload" not in items[0]
        assert items[1]["performance_label"] == "计入绩效"
        assert items[1]["total_score"] == 92.5

        # ── 列表：等级筛选（JSONB payload.summary.final_grade） ─────────
        graded = await call(
            "GET",
            f"/api/v1/voice/qc-reports/list?bus_team_id={team_a}&final_grade={quote('优秀')}",
        )
        assert graded.status_code == 200
        assert [item["report_id"] for item in graded.json()["data"]["items"]] == [report_a]

        not_scored_list = await call(
            "GET",
            f"/api/v1/voice/qc-reports/list?bus_team_id={team_b}&final_grade={quote('无有效评分')}",
        )
        assert not_scored_list.status_code == 200
        not_scored_items = not_scored_list.json()["data"]["items"]
        assert [item["report_id"] for item in not_scored_items] == [report_c]
        assert not_scored_items[0]["total_score"] is None
        assert not_scored_items[0]["counts_for_performance"] is False
        assert not_scored_items[0]["performance_label"] == "不计绩效"
        assert not_scored_items[0]["scoring_status"] == "not_scored"

        # ── 列表：时间范围（北京时间墙钟闭区间） ────────────────────────
        ranged = await call(
            "GET",
            f"/api/v1/voice/qc-reports/list?bus_team_id={team_a}"
            "&created_time=2026-06-01%2000:00:00&created_time=2026-06-01%2023:59:59",
        )
        assert ranged.status_code == 200
        assert [item["report_id"] for item in ranged.json()["data"]["items"]] == [report_a]

        # ── 详情：有子单（计入绩效） ──────────────────────────────────
        detail_a = await call("GET", f"/api/v1/voice/qc-reports/detail/{report_a}")
        assert detail_a.status_code == 200
        data_a = detail_a.json()["data"]
        assert data_a["work_order_detail"]["primary_ticket"]["ticket_id"] == ticket_a
        assert data_a["work_order_ticket"] == ticket_a
        assert data_a["total_score"] == 92.5
        assert data_a["final_grade"] == "优秀"
        assert data_a["counts_for_performance"] is True
        assert data_a["performance_label"] == "计入绩效"
        assert data_a["scoring"]["status"] == "scored"
        assert data_a["payload"]["summary"]["agent_name"] == "座席甲"

        # ── 详情：无子单（Q-27：只输出 interaction、按 Interaction 构造工单） ─
        detail_b = await call("GET", f"/api/v1/voice/qc-reports/detail/{report_b}")
        assert detail_b.status_code == 200
        data_b = detail_b.json()["data"]
        assert set(data_b["work_order_detail"]) == {"interaction"}
        assert data_b["work_order_detail"]["interaction"]["ticket_id"] == interaction_b
        assert data_b["work_order"]["external_ticket_id"] == interaction_b
        assert data_b["work_order"]["ticket_id"] == interaction_b
        assert data_b["work_order"]["agent_name"] == "座席乙"
        assert data_b["work_order"]["channel"] == "chat"
        assert "work_order_ticket" not in data_b["summary"]
        assert data_b["work_order_ticket"] is None
        assert data_b["related_tickets"] == []

        # ── 详情：无有效评分（Q-34：不计绩效、不显示 0 分） ─────────────
        detail_c = await call("GET", f"/api/v1/voice/qc-reports/detail/{report_c}")
        assert detail_c.status_code == 200
        data_c = detail_c.json()["data"]
        assert data_c["total_score"] is None
        assert data_c["scoring_status"] == "not_scored"
        assert data_c["final_grade"] == "无有效评分"
        assert data_c["counts_for_performance"] is False
        assert data_c["performance_label"] == "不计绩效"
        assert data_c["summary"]["total_score"] is None
        assert data_c["summary"]["final_grade"] == "无有效评分"
        assert data_c["scoring"]["total_score"] is None
        assert data_c["scoring"]["ai_score"] is None
        assert data_c["scoring"]["status"] == "not_scored"

        # ── 详情：不存在 404 ──────────────────────────────────────────
        missing = await call("GET", f"/api/v1/voice/qc-reports/detail/report-missing-{tag}")
        assert missing.status_code == 404
        assert "不存在" in missing.json()["msg"]
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(
                delete(VoiceQcReportModel).where(
                    VoiceQcReportModel.report_id.in_([report_a, report_b, report_c])
                )
            )


@requires_db
async def test_finding_lifecycle_and_evidence_validation() -> None:
    """管理发现：增改查、状态跟踪（resolved_time 写入 / 重开清空）、证据引用回查。"""
    await ensure_tables()
    tag = uuid.uuid4().hex[:10]
    job_id, result_id, report_id = f"job-f-{tag}", f"res-f-{tag}", f"rep-f-{tag}"
    interaction_id = f"int-f-{tag}"
    finding_id = f"finding-{tag}"
    rule_results = [
        {
            "rule_id": "R-1",
            "version_no": 1,
            "status": "scored",
            "raw_score": 60,
            "awarded_score": 6,
            "deduction": 4,
            "passed": False,
            "reason": "未通过",
        },
        {
            "rule_id": "R-2",
            "version_no": 1,
            "status": "scored",
            "raw_score": 90,
            "awarded_score": 9,
            "deduction": 1,
            "passed": True,
            "reason": "通过",
        },
    ]
    async with async_session_factory() as session, session.begin():
        session.add(
            VoiceQcJobModel(
                job_id=job_id,
                batch_id=f"batch-{tag}",
                result_id=result_id,
                interaction_id=interaction_id,
                bus_team_id=1,
                callback_url="http://test/callback",
            )
        )
        session.add(
            VoiceQcResultModel(
                job_id=job_id,
                result_id=result_id,
                status="scored",
                scoring_status="scored",
                total_score=Decimal("75.00"),
                final_grade="一般",
                rule_results=rule_results,
                category_results=[],
            )
        )
        session.add(
            VoiceQcReportModel(
                job_id=job_id,
                report_id=report_id,
                result_id=result_id,
                interaction_id=interaction_id,
                bus_team_id=1,
                payload={"summary": {"final_grade": "一般"}, "scoring": {"status": "scored"}},
            )
        )

    base_body: dict[str, Any] = {
        "finding_id": finding_id,
        "scope": "team",
        "scope_ref": {"team_ids": [1]},
        "type": f"cluster-{tag}",
        "severity": "high",
        "title": f"发现标题-{tag}",
        "description": "跨通话聚类",
        "evidence": {
            "report_ids": [report_id],
            "job_ids": [job_id],
            "result_ids": [result_id],
            "rule_ids": ["R-1"],
        },
        "suggestion": "开展辅导",
        "owner": f"owner-{tag}",
    }

    async def create_finding(body: dict[str, Any]) -> Any:
        return await call("POST", "/api/v1/voice/findings/create", body=json.dumps(body).encode())

    try:
        # ── 合法创建：证据引用全部回查通过 ─────────────────────────────
        created = await create_finding(base_body)
        assert created.status_code == 200, created.text
        data = created.json()["data"]
        assert data["finding_id"] == finding_id
        assert data["status"] == "open"
        assert data["evidence"]["rule_ids"] == ["R-1"]
        assert data["resolved_time"] is None

        # ── 业务校验 ──────────────────────────────────────────────────
        duplicate = await create_finding(base_body)
        assert duplicate.status_code == 400
        assert "已存在" in duplicate.json()["msg"]

        missing_report = await create_finding(
            {**base_body, "finding_id": f"f-miss-{tag}", "evidence": {"report_ids": ["report-missing"]}}
        )
        assert missing_report.status_code == 400
        assert "不存在的单通报告" in missing_report.json()["msg"]

        unknown_rule = await create_finding(
            {
                **base_body,
                "finding_id": f"f-rule-{tag}",
                "evidence": {"job_ids": [job_id], "rule_ids": ["R-404"]},
            }
        )
        assert unknown_rule.status_code == 400
        assert "规则判定行不存在" in unknown_rule.json()["msg"]

        rule_only = await create_finding(
            {**base_body, "finding_id": f"f-only-{tag}", "evidence": {"rule_ids": ["R-1"]}}
        )
        assert rule_only.status_code == 400
        assert "需配合" in rule_only.json()["msg"]

        bad_shape = await create_finding(
            {**base_body, "finding_id": f"f-shape-{tag}", "evidence": {"job_ids": job_id}}
        )
        assert bad_shape.status_code == 400
        assert "字符串数组" in bad_shape.json()["msg"]

        bad_scope = await create_finding({**base_body, "finding_id": f"f-scope-{tag}", "scope": "galaxy"})
        assert bad_scope.status_code == 400
        assert "scope 非法" in bad_scope.json()["msg"]

        bad_severity = await create_finding({**base_body, "finding_id": f"f-sev-{tag}", "severity": "urgent"})
        assert bad_severity.status_code == 400
        assert "severity 非法" in bad_severity.json()["msg"]

        # ── 列表筛选 ──────────────────────────────────────────────────
        by_id = await call("GET", f"/api/v1/voice/findings/list?finding_id={finding_id}")
        assert by_id.status_code == 200
        assert by_id.json()["data"]["total"] == 1

        by_type = await call("GET", f"/api/v1/voice/findings/list?type={quote(base_body['type'])}")
        assert [item["finding_id"] for item in by_type.json()["data"]["items"]] == [finding_id]

        by_title = await call("GET", f"/api/v1/voice/findings/list?title={quote(tag)}")
        assert finding_id in [item["finding_id"] for item in by_title.json()["data"]["items"]]

        by_owner = await call("GET", f"/api/v1/voice/findings/list?owner={quote(f'owner-{tag}')}")
        assert finding_id in [item["finding_id"] for item in by_owner.json()["data"]["items"]]

        by_status = await call("GET", f"/api/v1/voice/findings/list?finding_id={finding_id}&status=resolved")
        assert by_status.json()["data"]["total"] == 0

        # ── 详情 ──────────────────────────────────────────────────────
        detail = await call("GET", f"/api/v1/voice/findings/detail/{finding_id}")
        assert detail.status_code == 200
        assert detail.json()["data"]["finding_id"] == finding_id

        missing_detail = await call("GET", f"/api/v1/voice/findings/detail/f-missing-{tag}")
        assert missing_detail.status_code == 404

        # ── 状态跟踪：resolved 自动写 resolved_time，重开清空 ───────────
        resolved = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"status": "resolved", "owner": f"owner2-{tag}"}).encode(),
        )
        assert resolved.status_code == 200
        resolved_data = resolved.json()["data"]
        assert resolved_data["status"] == "resolved"
        assert resolved_data["resolved_time"] is not None
        assert resolved_data["owner"] == f"owner2-{tag}"

        reopened = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"status": "open"}).encode(),
        )
        assert reopened.status_code == 200
        assert reopened.json()["data"]["status"] == "open"
        assert reopened.json()["data"]["resolved_time"] is None

        in_progress = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"status": "in_progress", "severity": "low"}).encode(),
        )
        assert in_progress.status_code == 200
        assert in_progress.json()["data"]["severity"] == "low"
        assert in_progress.json()["data"]["resolved_time"] is None

        # ── 更新校验 ──────────────────────────────────────────────────
        bad_evidence = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"evidence": {"result_ids": [f"res-missing-{tag}"]}}).encode(),
        )
        assert bad_evidence.status_code == 400
        assert "不存在的判定结果" in bad_evidence.json()["msg"]

        bad_update_severity = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"severity": "urgent"}).encode(),
        )
        assert bad_update_severity.status_code == 400
        assert "severity 非法" in bad_update_severity.json()["msg"]

        bad_update_status = await call(
            "PUT",
            f"/api/v1/voice/findings/update/{finding_id}",
            body=json.dumps({"status": "closed"}).encode(),
        )
        assert bad_update_status.status_code == 400
        assert "status 非法" in bad_update_status.json()["msg"]

        missing_update = await call(
            "PUT",
            f"/api/v1/voice/findings/update/f-missing-{tag}",
            body=json.dumps({"status": "open"}).encode(),
        )
        assert missing_update.status_code == 404
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(delete(VoiceFindingModel).where(VoiceFindingModel.finding_id == finding_id))
            await session.execute(delete(VoiceQcReportModel).where(VoiceQcReportModel.report_id == report_id))
            await session.execute(delete(VoiceQcResultModel).where(VoiceQcResultModel.result_id == result_id))
            await session.execute(delete(VoiceQcJobModel).where(VoiceQcJobModel.job_id == job_id))


@requires_db
async def test_review_original_snapshot_and_separation_of_duties() -> None:
    """复核申诉：原值从 qc_result 快照保留（不改原判定）、新行记录覆写、决定人 ≠ 发起人。"""
    await ensure_tables()
    tag = uuid.uuid4().hex[:10]
    job_id, result_id = f"job-r-{tag}", f"res-r-{tag}"
    interaction_id = f"int-r-{tag}"
    review_1, review_2, review_3 = f"review-{tag}-1", f"review-{tag}-2", f"review-{tag}-3"
    rule_results = [
        {
            "rule_id": "R-1",
            "version_no": 1,
            "status": "scored",
            "raw_score": 70,
            "awarded_score": 7,
            "deduction": 3,
            "passed": False,
            "reason": "未通过",
        },
        {
            "rule_id": "R-2",
            "version_no": 1,
            "status": "scored",
            "raw_score": 90,
            "awarded_score": 9,
            "deduction": 1,
            "passed": True,
            "reason": "通过",
        },
    ]
    category_results = [{"category_id": "C-1", "score": 85.0}]
    async with async_session_factory() as session, session.begin():
        session.add(
            VoiceQcJobModel(
                job_id=job_id,
                batch_id=f"batch-r-{tag}",
                result_id=result_id,
                interaction_id=interaction_id,
                bus_team_id=1,
                callback_url="http://test/callback",
            )
        )
        session.add(
            VoiceQcResultModel(
                job_id=job_id,
                result_id=result_id,
                status="scored",
                scoring_status="scored",
                total_score=Decimal("85.00"),
                final_grade="一般",
                rule_results=rule_results,
                category_results=category_results,
                summary={"team_name": "一组"},
            )
        )

    base_body: dict[str, Any] = {
        "review_id": review_1,
        "job_id": job_id,
        "result_id": result_id,
        "rule_id": "R-1",
        "review_type": "appeal",
        "reviewer_id": "agent-1",
        "reviewer_role": "agent",
        "original_value": {"rule_id": "FAKE-ORIGINAL"},
        "corrected_value": {"awarded_score": 10, "passed": True},
        "reason": "不服",
    }

    async def create_review(body: dict[str, Any]) -> Any:
        return await call("POST", "/api/v1/voice/reviews/create", body=json.dumps(body).encode())

    async def update_review(review_id: str, body: dict[str, Any]) -> Any:
        return await call(
            "PUT", f"/api/v1/voice/reviews/update/{review_id}", body=json.dumps(body).encode()
        )

    try:
        # ── 发起申诉：original_value 由服务端从 qc_result 快照（忽略客户端传入值） ──
        created = await create_review(base_body)
        assert created.status_code == 200, created.text
        data = created.json()["data"]
        assert data["status"] == "pending"
        assert data["original_value"] == rule_results[0]
        assert data["decided_by"] is None
        assert data["decided_time"] is None

        # 原始 qc_result 一个字段都没被改
        async with async_session_factory() as session:
            row = (
                await session.execute(
                    select(VoiceQcResultModel).where(VoiceQcResultModel.result_id == result_id)
                )
            ).scalars().one()
            assert row.rule_results == rule_results
            assert row.total_score == Decimal("85.00")
            assert row.final_grade == "一般"

        # ── 同一规则再发起修正：新行各自保留原值（覆写关系，不覆盖旧行 / 原判定） ──
        corrected = await create_review(
            {
                **base_body,
                "review_id": review_2,
                "review_type": "correction",
                "corrected_value": {"awarded_score": 9, "passed": True},
                "reason": "改为 9 分",
            }
        )
        assert corrected.status_code == 200
        assert corrected.json()["data"]["original_value"] == rule_results[0]
        first_detail = await call("GET", f"/api/v1/voice/reviews/detail/{review_1}")
        assert first_detail.json()["data"]["original_value"] == rule_results[0]

        # ── 整单申诉（rule_id=NULL）：原值快照整单摘要 ──────────────────
        whole_order = await create_review(
            {
                "review_id": review_3,
                "job_id": job_id,
                "result_id": result_id,
                "review_type": "appeal",
                "reviewer_id": "agent-2",
                "reviewer_role": "supervisor",
                "reason": "整单申诉",
            }
        )
        assert whole_order.status_code == 200
        data_3 = whole_order.json()["data"]
        assert data_3["rule_id"] is None
        assert data_3["original_value"]["scope"] == "whole_order"
        assert data_3["original_value"]["result_id"] == result_id
        assert data_3["original_value"]["job_id"] == job_id
        assert data_3["original_value"]["status"] == "scored"
        assert data_3["original_value"]["scoring_status"] == "scored"
        assert data_3["original_value"]["total_score"] == 85.0
        assert data_3["original_value"]["final_grade"] == "一般"
        assert data_3["original_value"]["category_results"] == category_results

        # ── 创建校验 ──────────────────────────────────────────────────
        duplicate = await create_review(base_body)
        assert duplicate.status_code == 400
        assert "复核记录已存在" in duplicate.json()["msg"]

        no_corrected = await create_review(
            {
                **base_body,
                "review_id": f"review-bad1-{tag}",
                "review_type": "correction",
                "corrected_value": None,
            }
        )
        assert no_corrected.status_code == 400
        assert "corrected_value" in no_corrected.json()["msg"]

        unknown_rule = await create_review({**base_body, "review_id": f"review-bad2-{tag}", "rule_id": "R-404"})
        assert unknown_rule.status_code == 400
        assert "规则判定结果不存在" in unknown_rule.json()["msg"]

        unknown_result = await create_review(
            {**base_body, "review_id": f"review-bad3-{tag}", "result_id": f"res-missing-{tag}"}
        )
        assert unknown_result.status_code == 400
        assert "判定结果不存在" in unknown_result.json()["msg"]

        wrong_job = await create_review({**base_body, "review_id": f"review-bad4-{tag}", "job_id": f"job-other-{tag}"})
        assert wrong_job.status_code == 400
        assert "不属于任务" in wrong_job.json()["msg"]

        bad_type = await create_review(
            {**base_body, "review_id": f"review-bad5-{tag}", "review_type": "refund"}
        )
        assert bad_type.status_code == 400
        assert "review_type 非法" in bad_type.json()["msg"]

        bad_role = await create_review(
            {**base_body, "review_id": f"review-bad6-{tag}", "reviewer_role": "boss"}
        )
        assert bad_role.status_code == 400
        assert "reviewer_role 非法" in bad_role.json()["msg"]

        # ── pending 阶段：可调整修正值，但不能填写决定字段 ───────────────
        decided_while_pending = await update_review(review_1, {"decided_by": "supervisor-1"})
        assert decided_while_pending.status_code == 400
        assert "不能填写决定人" in decided_while_pending.json()["msg"]

        adjusted = await update_review(
            review_1, {"corrected_value": {"awarded_score": 8, "passed": True}, "reason": "再核对"}
        )
        assert adjusted.status_code == 200
        assert adjusted.json()["data"]["status"] == "pending"
        assert adjusted.json()["data"]["corrected_value"] == {"awarded_score": 8, "passed": True}
        assert adjusted.json()["data"]["original_value"] == rule_results[0]

        bad_status = await update_review(review_1, {"status": "closed"})
        assert bad_status.status_code == 400
        assert "status 非法" in bad_status.json()["msg"]

        # ── 决定：决定人必填且不能与发起人相同 ───────────────────────────
        same_person = await update_review(review_1, {"status": "approved", "decided_by": "agent-1"})
        assert same_person.status_code == 400
        assert "不能与发起人相同" in same_person.json()["msg"]

        missing_decider = await update_review(review_1, {"status": "approved"})
        assert missing_decider.status_code == 400
        assert "必须填写决定人" in missing_decider.json()["msg"]

        approved = await update_review(review_1, {"status": "approved", "decided_by": "supervisor-1"})
        assert approved.status_code == 200
        approved_data = approved.json()["data"]
        assert approved_data["status"] == "approved"
        assert approved_data["decided_by"] == "supervisor-1"
        assert approved_data["decided_time"] is not None
        assert approved_data["original_value"] == rule_results[0]
        assert approved_data["corrected_value"] == {"awarded_score": 8, "passed": True}

        # 终态后不可再改
        final_again = await update_review(review_1, {"status": "rejected", "decided_by": "supervisor-1"})
        assert final_again.status_code == 400
        assert "已终态" in final_again.json()["msg"]

        # ── 列表筛选 ──────────────────────────────────────────────────
        by_rule = await call(
            "GET", f"/api/v1/voice/reviews/list?job_id={job_id}&rule_id=R-1&page_size=50"
        )
        assert by_rule.status_code == 200
        assert {item["review_id"] for item in by_rule.json()["data"]["items"]} == {review_1, review_2}

        by_pending = await call(
            "GET",
            f"/api/v1/voice/reviews/list?job_id={job_id}&reviewer_id=agent-2&review_type=appeal&status=pending",
        )
        assert by_pending.status_code == 200
        assert [item["review_id"] for item in by_pending.json()["data"]["items"]] == [review_3]

        by_approved = await call("GET", f"/api/v1/voice/reviews/list?job_id={job_id}&status=approved")
        assert [item["review_id"] for item in by_approved.json()["data"]["items"]] == [review_1]

        by_correction = await call(
            "GET",
            f"/api/v1/voice/reviews/list?job_id={job_id}&reviewer_id=agent-1&review_type=correction",
        )
        assert [item["review_id"] for item in by_correction.json()["data"]["items"]] == [review_2]

        # ── 详情 ──────────────────────────────────────────────────────
        detail = await call("GET", f"/api/v1/voice/reviews/detail/{review_3}")
        assert detail.status_code == 200
        assert detail.json()["data"]["review_id"] == review_3

        missing_detail = await call("GET", f"/api/v1/voice/reviews/detail/review-missing-{tag}")
        assert missing_detail.status_code == 404

        missing_update = await update_review(f"review-missing-{tag}", {"status": "approved", "decided_by": "x"})
        assert missing_update.status_code == 404
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(
                delete(VoiceReviewModel).where(
                    VoiceReviewModel.review_id.in_([review_1, review_2, review_3])
                )
            )
            await session.execute(delete(VoiceQcResultModel).where(VoiceQcResultModel.result_id == result_id))
            await session.execute(delete(VoiceQcJobModel).where(VoiceQcJobModel.job_id == job_id))


@requires_db
async def test_callback_ledger_list_filters_detail_and_404() -> None:
    """回调台账：筛选分页、详情含请求体/响应与同 job attempt 序列、不存在的行 404。"""
    await ensure_tables()
    tag = uuid.uuid4().hex[:10]
    job_a = f"job-cb-a-{tag}"
    job_b = f"job-cb-b-{tag}"
    target_a = f"https://gsi.example.com/callback-{tag}/a"
    target_b = f"https://other.example.com/cb-{tag}"
    async with async_session_factory() as session, session.begin():
        session.add_all(
            [
                VoiceQcCallbackLedgerModel(
                    job_id=job_a,
                    attempt=1,
                    callback_kind="accepted",
                    status="succeeded",
                    target_url=target_a,
                    request_payload={"code": 200, "data": {"accepted": 1}},
                    response_code=200,
                    response_body={"code": 200, "message": "success"},
                    started_time=datetime(2026, 6, 1, 2, 0, tzinfo=UTC),  # 北京时间 2026-06-01 10:00
                    finished_time=datetime(2026, 6, 1, 2, 0, 1, tzinfo=UTC),
                ),
                VoiceQcCallbackLedgerModel(
                    job_id=job_a,
                    attempt=2,
                    callback_kind="succeeded",
                    status="failed",
                    target_url=target_a,
                    request_payload={"code": 200, "data": {"accepted": 1, "rejected": []}},
                    response_code=200,
                    response_body={"code": 401, "message": "invalid signature"},
                    error_message="业务码 401：invalid signature",
                    started_time=datetime(2026, 6, 2, 2, 0, tzinfo=UTC),  # 北京时间 2026-06-02 10:00
                    finished_time=datetime(2026, 6, 2, 2, 0, 2, tzinfo=UTC),
                ),
                VoiceQcCallbackLedgerModel(
                    job_id=job_a,
                    attempt=3,
                    callback_kind="succeeded",
                    status="succeeded",
                    target_url=target_a,
                    request_payload={"code": 200, "data": {"accepted": 1, "rejected": []}},
                    response_code=200,
                    response_body={"code": 200, "message": "success"},
                    started_time=datetime(2026, 6, 2, 3, 0, tzinfo=UTC),  # 北京时间 2026-06-02 11:00
                    finished_time=datetime(2026, 6, 2, 3, 0, 1, tzinfo=UTC),
                ),
                VoiceQcCallbackLedgerModel(
                    job_id=job_b,
                    attempt=1,
                    callback_kind="accepted",
                    status="exhausted",
                    target_url=target_b,
                    request_payload={"code": 200, "data": {"accepted": 1}},
                    response_code=502,
                    response_text="<html>Bad Gateway</html>",
                    error_message="HTTP 502：Bad Gateway",
                    started_time=datetime(2026, 6, 3, 2, 0, tzinfo=UTC),  # 北京时间 2026-06-03 10:00
                    finished_time=datetime(2026, 6, 3, 2, 0, 3, tzinfo=UTC),
                ),
            ]
        )

    try:
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    select(VoiceQcCallbackLedgerModel).where(
                        VoiceQcCallbackLedgerModel.job_id.in_([job_a, job_b])
                    )
                )
            ).scalars().all()
        by_key = {(row.job_id, row.attempt): row.id for row in rows}
        assert len(by_key) == 4

        # ── 列表：job 筛选 + 按开始时间倒序 + 分页 ───────────────────────
        page1 = await call("GET", f"/api/v1/voice/callback-ledgers/list?job_id={job_a}&page_size=2")
        assert page1.status_code == 200, page1.text
        page_data = page1.json()["data"]
        assert page_data["total"] == 3
        assert page_data["has_next"] is True
        assert [item["attempt"] for item in page_data["items"]] == [3, 2]
        assert "request_payload" not in page_data["items"][0]
        assert "response_body" not in page_data["items"][0]
        assert page_data["items"][0]["status"] == "succeeded"
        assert page_data["items"][1]["error_message"] == "业务码 401：invalid signature"

        page2 = await call(
            "GET", f"/api/v1/voice/callback-ledgers/list?job_id={job_a}&page_no=2&page_size=2"
        )
        assert page2.status_code == 200
        page2_data = page2.json()["data"]
        assert page2_data["has_next"] is False
        assert [item["attempt"] for item in page2_data["items"]] == [1]
        assert page2_data["items"][0]["started_time"] == "2026-06-01 10:00:00"

        # ── 筛选：回调类型 / 状态 / 目标 URL 模糊 / 开始时间范围 ─────────
        by_kind = await call(
            "GET",
            f"/api/v1/voice/callback-ledgers/list?job_id={job_a}&callback_kind=accepted",
        )
        assert by_kind.status_code == 200
        assert [item["attempt"] for item in by_kind.json()["data"]["items"]] == [1]

        by_status = await call(
            "GET", f"/api/v1/voice/callback-ledgers/list?job_id={job_a}&status=failed"
        )
        assert by_status.status_code == 200
        assert [item["attempt"] for item in by_status.json()["data"]["items"]] == [2]

        by_url = await call(
            "GET", f"/api/v1/voice/callback-ledgers/list?target_url=cb-{tag}&page_size=50"
        )
        assert by_url.status_code == 200
        assert [item["id"] for item in by_url.json()["data"]["items"]] == [by_key[(job_b, 1)]]

        ranged = await call(
            "GET",
            f"/api/v1/voice/callback-ledgers/list?target_url=callback-{tag}"
            "&started_time=2026-06-02%2000:00:00&started_time=2026-06-02%2023:59:59",
        )
        assert ranged.status_code == 200, ranged.text
        assert [item["attempt"] for item in ranged.json()["data"]["items"]] == [3, 2]

        # ── 详情：请求体 / 响应体 / 状态码 / 错误信息 + 同 job 全部 attempt ──
        detail_a1 = await call("GET", f"/api/v1/voice/callback-ledgers/detail/{by_key[(job_a, 1)]}")
        assert detail_a1.status_code == 200, detail_a1.text
        data_a1 = detail_a1.json()["data"]
        assert data_a1["job_id"] == job_a
        assert data_a1["attempt"] == 1
        assert data_a1["callback_kind"] == "accepted"
        assert data_a1["status"] == "succeeded"
        assert data_a1["target_url"] == target_a
        assert data_a1["request_payload"] == {"code": 200, "data": {"accepted": 1}}
        assert data_a1["response_code"] == 200
        assert data_a1["response_body"] == {"code": 200, "message": "success"}
        assert data_a1["response_text"] is None
        assert data_a1["error_message"] is None
        assert data_a1["started_time"] == "2026-06-01 10:00:00"
        assert data_a1["finished_time"] == "2026-06-01 10:00:01"
        assert [item["attempt"] for item in data_a1["attempts"]] == [1, 2, 3]
        assert [item["status"] for item in data_a1["attempts"]] == [
            "succeeded",
            "failed",
            "succeeded",
        ]
        assert data_a1["attempts"][1]["error_message"] == "业务码 401：invalid signature"
        assert "request_payload" not in data_a1["attempts"][0]

        detail_b1 = await call("GET", f"/api/v1/voice/callback-ledgers/detail/{by_key[(job_b, 1)]}")
        assert detail_b1.status_code == 200, detail_b1.text
        data_b1 = detail_b1.json()["data"]
        assert data_b1["status"] == "exhausted"
        assert data_b1["response_body"] is None
        assert data_b1["response_text"] == "<html>Bad Gateway</html>"
        assert data_b1["error_message"] == "HTTP 502：Bad Gateway"
        assert [item["attempt"] for item in data_b1["attempts"]] == [1]

        # ── 详情：不存在的行 404 ──────────────────────────────────────
        missing = await call("GET", "/api/v1/voice/callback-ledgers/detail/2147483647")
        assert missing.status_code == 404
        assert "不存在" in missing.json()["msg"]
    finally:
        async with async_session_factory() as session, session.begin():
            await session.execute(
                delete(VoiceQcCallbackLedgerModel).where(
                    VoiceQcCallbackLedgerModel.job_id.in_([job_a, job_b])
                )
            )
