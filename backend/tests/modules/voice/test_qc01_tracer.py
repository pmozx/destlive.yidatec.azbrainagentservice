"""语音质检 qc01 受理（票 02 穿线 + 票 03 受理完备）：拒收 / 幂等 / 边界场景 / 验签与审计。

三条接缝各就各位，断言只打外部可见形状与落库行：

- **S1**：自签五头在进程内打 ``POST /v1/voice/qc/jobs:batch``（验签 / 幂等 / 后台流水线全走真实现）；
- **S2**：``gsi_contract.build_http_client`` 换成 ``httpx.MockTransport``，记录出站请求（含签名头）；
- **S3**：``qc-rule-judge`` 场景换成夹具发布版，记录取场景与 ``{{language}}`` 渲染入参。
"""

import json
import uuid
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.core import router_class
from app.core.agents import PURPOSE_QC_RULE_JUDGE, SceneAssets, build_profile
from app.core.clients import gsi_contract
from app.core.security_signature import (
    HEADER_CLIENT_ID,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_VERSION,
    SIGNATURE_HEADERS,
    SIGNATURE_VERSION,
    build_signed_headers,
    now_ms,
)
from app.modules.voice.qc_job import runner as runner_module
from app.modules.voice.qc_step.model import VOICE_QC_STEPS
from app.modules_api.base import errors as contract_errors

from tests.support import call, requires_db

QC_BATCH_PATH = "/v1/voice/qc/jobs:batch"
CALLBACK_URL = "https://gsi.example.com/gsi-api/internal/ai/qc-callback"
REJECT_TICKET_DATA_INCONSISTENT = (
    "TICKET_DATA_INCONSISTENT：多子单的处理人、业务团队或 release_id 不一致，无法合并质检"
)
REJECT_INTERACTION_CLOSE_TIME_MISSING = (
    "INTERACTION_CLOSE_TIME_MISSING：无子单且 interaction.close_time 缺失，无法选版"
)
QC01_SUMMARY = "qc01 批量提交语音质检任务"
#: 有录音时八步状态（录音拉取 succeeded、ASR 无转写 skipped）
STEP_STATUSES_WITH_RECORDING = [
    "succeeded",
    "skipped",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
]
#: 无录音时前两步都 skipped，其余步骤照常执行
STEP_STATUSES_WITHOUT_RECORDING = [
    "skipped",
    "skipped",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
    "succeeded",
]


def _qc_batch_payload(job_id: str) -> dict[str, Any]:
    """按 v3「质检任务提交示例」构造最简 BatchRequest（单子单 + 录音引用 + 预选 release）。"""
    batch_id = f"batch-{job_id}"
    result_id = f"result-{job_id}"
    task_input: dict[str, Any] = {
        "schema_version": "1.0",
        "job_id": job_id,
        "batch_id": batch_id,
        "result_id": result_id,
        "interaction_id": "IMS-DEMO-001",
        "call_id": "call-demo",
        "created_at": "2026-11-23T10:00:00+08:00",
        "callback_url": CALLBACK_URL,
        "bus_team_id": 5,
        "interaction": {
            "ticket_id": "IMS-DEMO-001",
            "bus_team_id": 5,
            "state": "Closed",
            "contact_type": "Phone",
            "short_description": "VPN连接异常",
            "requestor_id": "requestor-demo",
            "assigned_id": "agent-demo",
            "creator_id": "creator-demo",
            "creator_name": "示例创建人",
            "location": "上海",
            "solution": "重建VPN连接后恢复",
            "owned_by": "support-demo",
            "create_time": "2026-11-23T09:00:00",
            "close_time": "2026-11-23T09:30:00",
        },
        "tickets": [
            {
                "ticket_id": "INC-DEMO-001",
                "bus_team_id": 5,
                "ticket_type": "Incident",
                "short_description": "VPN连接异常",
                "category1": "网络",
                "category2": "远程访问",
                "category3": "VPN",
                "category4": "连接失败",
                "priority": "P2",
                "contact_type": "Phone",
                "state": "Closed Complete",
                "assignment_group": "Service Desk",
                "assigned_to": "示例座席",
                "assigned_id": "agent-demo",
                "requestor_id": "requestor-demo",
                "requestor_name": "示例申请人",
                "resolved_by": "agent-demo",
                "resolved_time": "2026-11-23T09:25:00",
                "create_time": "2026-11-23T09:00:00",
                "close_time": "2026-11-23T09:30:00",
                "updated_time": "2026-11-23T09:30:00",
                "is_primary": True,
                "link_source": "interaction_related",
                "call_id": "call-demo",
                "detail": {
                    "description": "VPN连接异常",
                    "work_notes": "检查网络并重置连接",
                    "solution": "重新建立VPN连接",
                    "solution_kb_id": "KB-0000046",
                    "conversation": "用户确认已恢复",
                    "ext_prop": "{\"source\":\"demo\"}",
                },
            }
        ],
        "recording": {
            "call_id": "call-demo",
            "storage_type": "obs",
            "oss_key": "qc/recordings/call-demo.mp3",
            "url": "https://storage.example.com/recording.mp3",
            "udesk_url": "https://recording.example.com/call-demo.mp3",
            "duration_sec": 60,
            "size_bytes": 960000,
            "agent_name": "示例座席",
            "customer_number": "00000000000",
            "begin_at": "2026-11-23 09:10:00",
            "end_at": "2026-11-23 09:11:00",
            "format": "mp3",
        },
        "assignment_context": [
            {
                "ticket_id": "INC-DEMO-001",
                "bus_team_id": 5,
                "assigned_id": "agent-demo",
                "team_id": 5,
                "team_name": "示例团队",
                "closed_at": "2026-11-23T09:30:00",
                "release_id": "categories:1",
                "matched_by": "assigned_id_to_username",
            }
        ],
        "options": {
            "language": "zh-CN",
            "asr": "ai",
            "rerun": False,
            "reason": None,
            "trigger": "manual",
            "test_only": False,
        },
        "scoring_policy": "exclude_not_applicable_v1",
    }
    return {
        "batch_id": batch_id,
        "callback_url": CALLBACK_URL,
        "jobs": [
            {
                "job_id": job_id,
                "result_id": result_id,
                "interaction_id": "IMS-DEMO-001",
                "call_id": "call-demo",
                "input": task_input,
            }
        ],
    }


def _batch_payload(*job_ids: str) -> dict[str, Any]:
    """把多条单任务正文拼成一个共用 batch_id / callback_url 的批次（部分拒收用）。"""
    batch_id = f"batch-{uuid.uuid4().hex[:10]}"
    jobs: list[dict[str, Any]] = []
    for job_id in job_ids:
        job = _qc_batch_payload(job_id)["jobs"][0]
        job["input"]["batch_id"] = batch_id
        jobs.append(job)
    return {"batch_id": batch_id, "callback_url": CALLBACK_URL, "jobs": jobs}


def _apply_no_ticket_shape(payload: dict[str, Any]) -> None:
    """把单任务正文改成 v3 §1.7 无子单形状：tickets 空、上下文以 interaction 为键。"""
    job = payload["jobs"][0]
    task_input = job["input"]
    interaction = task_input["interaction"]
    task_input["tickets"] = []
    context = task_input["assignment_context"][0]
    context.update(
        {
            "ticket_id": task_input["interaction_id"],
            "bus_team_id": task_input["bus_team_id"],
            "assigned_id": interaction.get("assigned_id"),
            "closed_at": interaction.get("close_time"),
            "matched_by": "interaction_close_time",
        }
    )
    task_input["assignment_context"] = [context]


def _clear_recording(payload: dict[str, Any]) -> None:
    """把单任务正文改成无录音形状：外层与 input 的 call_id 清空、recording 置 null。"""
    job = payload["jobs"][0]
    job["call_id"] = None
    task_input = job["input"]
    task_input.pop("call_id", None)
    task_input["recording"] = None


def _capture_audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """把审计落库派发换成收集：只看组装出的记录，不写审计表。"""
    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(router_class, "_schedule_write", captured.append)
    return captured


def _rows_are_empty(rows: dict[str, Any]) -> bool:
    """任务未受理时相关表均无行。"""
    return (
        rows["job"] is None
        and rows["steps"] == []
        and rows["result"] is None
        and rows["report"] is None
        and rows["ledgers"] == []
    )


def _body(payload: dict[str, Any]) -> bytes:
    """契约正文按原始字节发送：签名摘要与幂等摘要都吃这一份。"""
    return json.dumps(payload, ensure_ascii=False).encode()


def _signed_headers(method: str, path: str, *, body: bytes = b"") -> dict[str, str]:
    """每次单发一个新 nonce：幂等回放用例必须绕过「nonce 重放」这层拒绝。"""
    return build_signed_headers(
        settings.CONTRACT_V1_SHARED_SECRET,
        client_id=settings.CONTRACT_V1_CLIENT_ID,
        method=method,
        path=path,
        body=body,
        nonce=f"qc-{uuid.uuid4().hex}",
    )


async def _post_qc(body: bytes) -> httpx.Response:
    """S1：带五头签名打 qc01。"""
    return await call(
        "POST", QC_BATCH_PATH, body=body, headers=_signed_headers("POST", QC_BATCH_PATH, body=body)
    )


def _stub_gsi_contract(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """S2：把出站客户端换成假传输层，记录发往 GSI 的请求并固定回 200。"""
    outbound: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        """收集出站请求（方法 / URL / 归一化头 / 解析后的正文）并回固定成功。"""
        outbound.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {key.lower(): value for key, value in request.headers.items()},
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"code": 200, "message": "success"})

    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", "unit-test-gsi-secret")
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", "ai-service")
    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return outbound


def _stub_qc_scene(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """S3：把 qc-rule-judge 场景换成夹具发布版，记录取场景与模板渲染的变量。"""
    events: list[dict[str, Any]] = []

    class _SpyTemplate:
        """模板替身：只记录每轮传入的变量覆盖，正文给可识别短文本。"""

        name = "qc-rule-judge"
        version = 1

        def render(self, overrides: dict[str, Any] | None = None) -> str:
            """记录本轮覆盖变量并返回骨架短文本。"""
            events.append({"render": dict(overrides or {})})
            return "规则判定骨架"

    class _Runtime:
        """运行时替身：只对 qc-rule-judge 出夹具资产。"""

        async def scene(self, scene_key: str) -> SceneAssets:
            """记录取用的场景键并返回夹具资产。"""
            events.append({"scene": scene_key})
            return SceneAssets(
                key=scene_key,
                purpose=PURPOSE_QC_RULE_JUDGE,
                graph=False,
                template=_SpyTemplate(),
                profile=build_profile(PURPOSE_QC_RULE_JUDGE, key="default", model="default"),
                model_key="default",
            )

    monkeypatch.setattr(runner_module, "get_agent_runtime", lambda: _Runtime())
    return events


async def _cleanup_qc_jobs(job_ids: list[str]) -> None:
    """清掉五张任务相关表与幂等台账，避免用例互相污染（质检没有业务删除入口）。"""
    from sqlalchemy import delete

    from app.core.database import async_session_factory
    from app.modules.system.idempotency.model import SystemIdempotencyModel
    from app.modules.voice.qc_callback_ledger.model import VoiceQcCallbackLedgerModel
    from app.modules.voice.qc_job.model import VoiceQcJobModel
    from app.modules.voice.qc_report.model import VoiceQcReportModel
    from app.modules.voice.qc_result.model import VoiceQcResultModel
    from app.modules.voice.qc_step.model import VoiceQcStepModel

    async with async_session_factory() as session:
        for model in (
            VoiceQcCallbackLedgerModel,
            VoiceQcReportModel,
            VoiceQcResultModel,
            VoiceQcStepModel,
            VoiceQcJobModel,
        ):
            await session.execute(delete(model).where(model.job_id.in_(job_ids)))
        await session.execute(
            delete(SystemIdempotencyModel).where(SystemIdempotencyModel.biz_id.in_(job_ids))
        )
        await session.commit()


async def _fetch_qc_rows(job_id: str) -> dict[str, Any]:
    """读回一条任务在各台账表里的行（步骤按 seq 排序）。"""
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.modules.voice.qc_callback_ledger.model import VoiceQcCallbackLedgerModel
    from app.modules.voice.qc_job.model import VoiceQcJobModel
    from app.modules.voice.qc_report.model import VoiceQcReportModel
    from app.modules.voice.qc_result.model import VoiceQcResultModel
    from app.modules.voice.qc_step.model import VoiceQcStepModel

    async with async_session_factory() as session:
        job = (
            await session.execute(select(VoiceQcJobModel).where(VoiceQcJobModel.job_id == job_id))
        ).scalar_one_or_none()
        steps = list(
            (
                await session.execute(
                    select(VoiceQcStepModel)
                    .where(VoiceQcStepModel.job_id == job_id)
                    .order_by(VoiceQcStepModel.seq)
                )
            ).scalars()
        )
        result = (
            await session.execute(select(VoiceQcResultModel).where(VoiceQcResultModel.job_id == job_id))
        ).scalar_one_or_none()
        report = (
            await session.execute(select(VoiceQcReportModel).where(VoiceQcReportModel.job_id == job_id))
        ).scalar_one_or_none()
        ledgers = list(
            (
                await session.execute(
                    select(VoiceQcCallbackLedgerModel)
                    .where(VoiceQcCallbackLedgerModel.job_id == job_id)
                    .order_by(VoiceQcCallbackLedgerModel.id)
                )
            ).scalars()
        )
    return {"job": job, "steps": steps, "result": result, "report": report, "ledgers": ledgers}


@requires_db
async def test_qc01_single_job_tracer_runs_all_steps_and_callback(monkeypatch) -> None:
    """S1+S2+S3 主路径：受理 → 八步台账 → 结果/报告落库 → 回调成功落 succeeded 台账。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    body = _body(payload)
    try:
        response = await _post_qc(body)
        assert response.status_code == 200
        assert response.json() == {
            "code": 200,
            "message": "success",
            "data": {"accepted": 1, "rejected": []},
        }

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert job.status == "succeeded"
        assert job.attempt == 1
        assert job.finished_time is not None
        assert job.error_code is None and job.error_message is None
        assert job.rule_release_id == "categories:1"
        assert job.rule_set_snapshot["release_id"] == "categories:1"
        assert job.rule_set_snapshot["source"] == "assignment_context"
        assert job.callback_url == CALLBACK_URL
        assert job.scoring_policy == "exclude_not_applicable_v1"
        # 入参数组与嵌套对象原样进 JSONB
        job_input = payload["jobs"][0]["input"]
        assert job.tickets == job_input["tickets"]
        assert job.interaction == job_input["interaction"]
        assert job.assignment_context == job_input["assignment_context"]
        assert job.recording == job_input["recording"]
        assert job.options == job_input["options"]
        # 时间字符串不转成时间列
        assert job.interaction["create_time"] == "2026-11-23T09:00:00"
        assert isinstance(job.interaction["close_time"], str)
        assert job.tickets[0]["create_time"] == "2026-11-23T09:00:00"

        # 八步各一行、顺序驱动、带 attempt，且终态都已回写
        steps = rows["steps"]
        assert [step.step for step in steps] == list(VOICE_QC_STEPS)
        assert [step.seq for step in steps] == list(range(1, len(VOICE_QC_STEPS) + 1))
        assert all(step.attempt == 1 for step in steps)
        assert all(step.finished_time is not None for step in steps)
        assert [step.status for step in steps] == [
            "succeeded",
            "skipped",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
        ]
        judge_output = steps[4].output
        assert judge_output["template"] == "qc-rule-judge@v1"
        assert judge_output["rule_results"][0]["rule_id"] == "rule-placeholder"
        assert judge_output["rule_results"][0]["status"] in {"scored", "missing", "not_applicable"}
        assert steps[6].output == {"report_id": f"report-{job_id}", "ticket_count": 1}
        assert steps[7].output == {"callback_status": "succeeded", "response_code": 200}

        result = rows["result"]
        assert result is not None
        assert result.result_id == payload["jobs"][0]["result_id"]
        assert result.status == "scored"
        assert result.scoring_status == "scored"
        assert float(result.total_score) == 100.0
        assert result.final_grade == "优秀"
        assert result.rule_results[0]["rule_id"] == "rule-placeholder"
        assert result.rule_results[0]["awarded_score"] == 100.0
        assert result.rule_results[0]["deduction"] == 0.0
        assert result.rule_results[0]["passed"] is True
        assert result.rule_results[0]["evidence"] == []
        assert result.category_results == [
            {
                "category_id": "cat-placeholder",
                "score": 100.0,
                "passed": True,
                "reason": "端到端穿线占位聚合",
                "status": "scored",
            }
        ]
        assert result.summary["work_order_ticket"] == "INC-DEMO-001"
        assert result.summary["agent_name"] == "示例座席"
        assert result.summary["team_name"] == "示例团队"
        assert result.summary["channel"] == "Phone"
        assert result.summary["ticket_type"] == "Incident"
        assert result.summary["ai_summary"] == ""
        assert result.summary["interaction_id"] == "IMS-DEMO-001"
        assert result.summary["total_score"] == 100.0
        assert result.summary["final_grade"] == "优秀"
        assert result.related_tickets == []

        report = rows["report"]
        assert report is not None
        assert report.report_id == f"report-{job_id}"
        assert report.result_id == payload["jobs"][0]["result_id"]
        assert report.interaction_id == "IMS-DEMO-001"
        assert report.bus_team_id == 5
        report_payload = report.payload
        assert report_payload["schema_version"] == "4.0"
        assert report_payload["job_id"] == job_id
        assert report_payload["batch_id"] == f"batch-{job_id}"
        assert report_payload["result_id"] == payload["jobs"][0]["result_id"]
        assert report_payload["status"] == "completed"
        assert report_payload["is_mock"] is False
        assert report_payload["summary"]["work_order_ticket"] == "INC-DEMO-001"
        assert report_payload["summary"]["agent_name"] == "示例座席"
        assert report_payload["summary"]["total_score"] == 100.0
        assert report_payload["work_order"]["external_ticket_id"] == "INC-DEMO-001"
        assert report_payload["work_order"]["ticket_id"] == "INC-DEMO-001"
        assert report_payload["work_order"]["agent_name"] == "示例座席"
        assert report_payload["work_order"]["channel"] == "Phone"
        assert report_payload["work_order_detail"]["primary_ticket"]["ticket_id"] == "INC-DEMO-001"
        assert (
            report_payload["work_order_detail"]["interaction"]["close_time"]
            == "2026-11-23T09:30:00"
        )
        assert report_payload["recording"] == {
            "id": "call-demo",
            "call_id": "call-demo",
            "url": "https://storage.example.com/recording.mp3",
            "duration_seconds": 60,
        }
        assert report_payload["call_record"] == {
            "external_call_id": "call-demo",
            "agent_name": "示例座席",
            "channel": "Phone",
            "duration_seconds": 60,
        }
        assert report_payload["rule_release_id"] == "categories:1"
        assert report_payload["score_owner"] == "ai"
        assert report_payload["scoring_model"] == "category_rule"
        assert report_payload["transcript_segments"] == []
        assert report_payload["consistency_checks"] == []
        assert report_payload["improvement_advice"] == ""
        scoring = report_payload["scoring"]
        assert scoring["status"] == "scored"
        assert scoring["total_score"] == 100.0
        assert scoring["ai_score"] == 100.0
        assert scoring["final_grade"] == "优秀"
        assert scoring["dimension_scores"] == {}
        assert scoring["risks"] == []
        assert report_payload["category_results"] == result.category_results
        assert report_payload["rule_results"] == result.rule_results
        assert report_payload["related_tickets"][0]["number"] == "INC-DEMO-001"

        # 回调台账：恰一行 succeeded，含全量请求正文与响应投影
        ledgers = rows["ledgers"]
        assert len(ledgers) == 1
        ledger = ledgers[0]
        assert ledger.status == "succeeded"
        assert ledger.callback_kind == "succeeded"
        assert ledger.attempt == 1
        assert ledger.target_url == CALLBACK_URL
        assert ledger.response_code == 200
        assert ledger.response_body == {"code": 200, "message": "success"}
        assert ledger.response_text is None
        assert ledger.error_message is None
        assert ledger.finished_time is not None
        assert ledger.request_payload["job_id"] == job_id
        assert ledger.request_payload["result_id"] == payload["jobs"][0]["result_id"]
        assert ledger.request_payload["batch_id"] == f"batch-{job_id}"
        assert ledger.request_payload["interaction_id"] == "IMS-DEMO-001"
        assert ledger.request_payload["status"] == "succeeded"
        assert ledger.request_payload["progress"] == 100
        assert ledger.request_payload["result"] == report_payload

        # S2：出站只发一次，带五签名头与同源正文
        assert len(outbound) == 1
        sent = outbound[0]
        assert sent["method"] == "POST"
        assert sent["url"] == CALLBACK_URL
        assert sent["body"] == ledger.request_payload
        sent_headers = sent["headers"]
        for header in (
            HEADER_VERSION,
            HEADER_CLIENT_ID,
            HEADER_TIMESTAMP,
            HEADER_NONCE,
            HEADER_SIGNATURE,
        ):
            assert header.lower() in sent_headers
        assert sent_headers[HEADER_VERSION.lower()] == SIGNATURE_VERSION
        assert sent_headers[HEADER_CLIENT_ID.lower()] == "ai-service"
        timestamp = sent_headers[HEADER_TIMESTAMP.lower()]
        assert timestamp.isdigit() and len(timestamp) == 13
        assert len(sent_headers[HEADER_SIGNATURE.lower()]) == 64
        assert sent_headers["content-type"] == "application/json"

        # S3：规则判定走场景注入缝，按 options.language 重渲染模板
        assert events == [{"scene": "qc-rule-judge"}, {"render": {"language": "zh-CN"}}]
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_replay_returns_first_receipt_and_conflict_rejects_changed_body(
    monkeypatch,
) -> None:
    """同 job_id 同正文重发回放首次回执（不重跑流水线）；同 job_id 异正文 409。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    body = _body(payload)
    try:
        first = await _post_qc(body)
        assert first.status_code == 200
        assert first.headers.get("x-idempotent-replay") is None

        replayed = await _post_qc(body)
        assert replayed.status_code == 200
        assert replayed.json() == first.json()
        assert replayed.headers.get("x-idempotent-replay") == "true"

        rows = await _fetch_qc_rows(job_id)
        assert len(rows["steps"]) == len(VOICE_QC_STEPS)
        assert len(rows["ledgers"]) == 1
        assert len(outbound) == 1
        assert len(events) == 2

        changed = _qc_batch_payload(job_id)
        changed["jobs"][0]["input"]["tickets"][0]["short_description"] = "VPN 连接抖动"
        conflict = await _post_qc(_body(changed))
        assert conflict.status_code == 409
        error = conflict.json()["error"]
        assert error["code"] == contract_errors.IDEMPOTENCY_CONFLICT
        assert error["retryable"] is False
        assert job_id in error["message"]
        assert len(outbound) == 1
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_rejects_inconsistent_tickets_and_missing_close_time(monkeypatch) -> None:
    """受理拒收进 rejected[]：多子单处理人不一致 / 无子单缺 close_time（缺键或 null），均不落任务不跑流水线。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    inconsistent_job = f"qc-{uuid.uuid4().hex[:12]}"
    missing_close_job = f"qc-{uuid.uuid4().hex[:12]}"
    null_close_job = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        inconsistent = _qc_batch_payload(inconsistent_job)
        tickets = inconsistent["jobs"][0]["input"]["tickets"]
        second_ticket = dict(tickets[0])
        second_ticket.update(
            {"ticket_id": "INC-DEMO-002", "is_primary": False, "assigned_id": "agent-other"}
        )
        tickets.append(second_ticket)
        resp = await _post_qc(_body(inconsistent))
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "accepted": 0,
            "rejected": [{"job_id": inconsistent_job, "reason": REJECT_TICKET_DATA_INCONSISTENT}],
        }

        missing_close = _qc_batch_payload(missing_close_job)
        _apply_no_ticket_shape(missing_close)
        del missing_close["jobs"][0]["input"]["interaction"]["close_time"]
        resp = await _post_qc(_body(missing_close))
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "accepted": 0,
            "rejected": [
                {"job_id": missing_close_job, "reason": REJECT_INTERACTION_CLOSE_TIME_MISSING}
            ],
        }

        null_close = _qc_batch_payload(null_close_job)
        _apply_no_ticket_shape(null_close)
        null_close["jobs"][0]["input"]["interaction"]["close_time"] = None
        resp = await _post_qc(_body(null_close))
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "accepted": 0,
            "rejected": [
                {"job_id": null_close_job, "reason": REJECT_INTERACTION_CLOSE_TIME_MISSING}
            ],
        }

        for job_id in (inconsistent_job, missing_close_job, null_close_job):
            assert _rows_are_empty(await _fetch_qc_rows(job_id))
        assert outbound == []
        assert events == []
    finally:
        await _cleanup_qc_jobs([inconsistent_job, missing_close_job, null_close_job])


@requires_db
async def test_qc01_no_ticket_job_uses_interaction_as_work_order(monkeypatch) -> None:
    """无子单但 close_time 齐全：合法受理并保全字段，报告按 Q-27 用 interaction 顶 work_order。

    真实选版基准落到 interaction.close_time 的查目录逻辑归票 04，本票只锁定受理与字段保全。
    """
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    _apply_no_ticket_shape(payload)
    job_input = payload["jobs"][0]["input"]
    body = _body(payload)
    try:
        response = await _post_qc(body)
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.tickets == []
        assert job.interaction == job_input["interaction"]
        assert isinstance(job.interaction["close_time"], str)
        assert job.interaction["close_time"] == "2026-11-23T09:30:00"
        assert job.assignment_context == job_input["assignment_context"]
        context = job.assignment_context[0]
        assert context["ticket_id"] == job.interaction_id == "IMS-DEMO-001"
        assert context["bus_team_id"] == job.bus_team_id == 5
        assert context["closed_at"] == job.interaction["close_time"]
        assert context["matched_by"] == "interaction_close_time"
        assert context["release_id"] == "categories:1"

        report = rows["report"]
        assert report is not None
        report_payload = report.payload
        summary = report_payload["summary"]
        assert "work_order_ticket" not in summary
        assert summary["agent_name"] == "agent-demo"
        assert summary["ticket_type"] == "Interaction"
        assert summary["channel"] == "Phone"
        assert summary["interaction_id"] == "IMS-DEMO-001"
        assert "primary_ticket" not in report_payload["work_order_detail"]
        assert report_payload["work_order_detail"] == {"interaction": job_input["interaction"]}
        assert report_payload["work_order"]["external_ticket_id"] == "IMS-DEMO-001"
        assert report_payload["work_order"]["ticket_id"] == "IMS-DEMO-001"
        assert report_payload["work_order"]["agent_name"] == "agent-demo"
        assert report_payload["work_order"]["channel"] == "Phone"
        assert report_payload["related_tickets"] == []
        assert report_payload["call_id"] == "call-demo"
        assert report_payload["call_record"]["external_call_id"] == "call-demo"
        assert len(outbound) == 1
        assert len(rows["ledgers"]) == 1
        assert rows["ledgers"][0].status == "succeeded"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_partial_rejection_keeps_good_jobs_and_replays_rejected_first(
    monkeypatch,
) -> None:
    """部分拒收不阻断其余条目；首条被拒的批次回放时仍回首次回执（X-Idempotent-Replay）。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    bad_job = f"qc-{uuid.uuid4().hex[:12]}"
    good_job_1 = f"qc-{uuid.uuid4().hex[:12]}"
    good_job_2 = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _batch_payload(bad_job, good_job_1, good_job_2)
    tickets = payload["jobs"][0]["input"]["tickets"]
    second_ticket = dict(tickets[0])
    second_ticket.update(
        {"ticket_id": "INC-DEMO-002", "is_primary": False, "assigned_id": "agent-other"}
    )
    tickets.append(second_ticket)
    body = _body(payload)
    expected_receipt = {
        "code": 200,
        "message": "success",
        "data": {
            "accepted": 2,
            "rejected": [{"job_id": bad_job, "reason": REJECT_TICKET_DATA_INCONSISTENT}],
        },
    }
    try:
        first = await _post_qc(body)
        assert first.status_code == 200
        assert first.headers.get("x-idempotent-replay") is None
        assert first.json() == expected_receipt

        assert _rows_are_empty(await _fetch_qc_rows(bad_job))
        for job_id in (good_job_1, good_job_2):
            rows = await _fetch_qc_rows(job_id)
            job = rows["job"]
            assert job is not None and job.status == "succeeded"
            assert [step.status for step in rows["steps"]] == STEP_STATUSES_WITH_RECORDING
            assert rows["report"] is not None
            assert len(rows["ledgers"]) == 1
            assert rows["ledgers"][0].status == "succeeded"
        assert [sent["body"]["job_id"] for sent in outbound] == [good_job_1, good_job_2]
        assert len(events) == 4

        replayed = await _post_qc(body)
        assert replayed.status_code == 200
        assert replayed.headers.get("x-idempotent-replay") == "true"
        assert replayed.json() == expected_receipt
        assert [sent["body"]["job_id"] for sent in outbound] == [good_job_1, good_job_2]
        assert len(events) == 4
        for job_id in (good_job_1, good_job_2):
            rows = await _fetch_qc_rows(job_id)
            assert len(rows["steps"]) == len(VOICE_QC_STEPS)
            assert len(rows["ledgers"]) == 1
    finally:
        await _cleanup_qc_jobs([bad_job, good_job_1, good_job_2])


@requires_db
async def test_qc01_rejects_inconsistent_assignee_team_and_release_dimensions(monkeypatch) -> None:
    """多子单三个维度（处理人 / 业务团队 / release_id）任一不一致都拒收 TICKET_DATA_INCONSISTENT。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    assignee_job = f"qc-{uuid.uuid4().hex[:12]}"
    team_job = f"qc-{uuid.uuid4().hex[:12]}"
    release_job = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _batch_payload(assignee_job, team_job, release_job)
    jobs = payload["jobs"]

    assignee_input = jobs[0]["input"]
    second_assignee = dict(assignee_input["tickets"][0])
    second_assignee.update(
        {"ticket_id": "INC-DEMO-002", "is_primary": False, "assigned_id": "agent-other"}
    )
    assignee_input["tickets"].append(second_assignee)

    team_input = jobs[1]["input"]
    second_team = dict(team_input["tickets"][0])
    second_team.update({"ticket_id": "INC-DEMO-003", "is_primary": False, "bus_team_id": 6})
    team_input["tickets"].append(second_team)

    release_input = jobs[2]["input"]
    second_release = dict(release_input["assignment_context"][0])
    second_release.update({"ticket_id": "INC-DEMO-004", "release_id": "categories:2"})
    release_input["assignment_context"].append(second_release)

    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {
            "accepted": 0,
            "rejected": [
                {"job_id": assignee_job, "reason": REJECT_TICKET_DATA_INCONSISTENT},
                {"job_id": team_job, "reason": REJECT_TICKET_DATA_INCONSISTENT},
                {"job_id": release_job, "reason": REJECT_TICKET_DATA_INCONSISTENT},
            ],
        }
        for job_id in (assignee_job, team_job, release_job):
            assert _rows_are_empty(await _fetch_qc_rows(job_id))
        assert outbound == []
        assert events == []
    finally:
        await _cleanup_qc_jobs([assignee_job, team_job, release_job])


@requires_db
async def test_qc01_no_recording_job_is_accepted_and_skips_recording_steps(monkeypatch) -> None:
    """无录音（call_id 为空、recording=null）照常受理，前两步 skipped、后续照常出报告与回调。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    _clear_recording(payload)
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.call_id is None
        assert job.recording is None
        steps = rows["steps"]
        assert [step.status for step in steps] == STEP_STATUSES_WITHOUT_RECORDING
        assert steps[0].error_message == "无可用录音（recording 为空），跳过录音拉取。"
        assert steps[1].error_message == "无可用转写文本（ASR 接入在后续票据），跳过转写。"

        report = rows["report"]
        assert report is not None
        report_payload = report.payload
        assert report_payload["recording"] == {}
        assert report_payload["call_id"] is None
        assert report_payload["call_record"] == {
            "external_call_id": None,
            "agent_name": "示例座席",
            "channel": "Phone",
            "duration_seconds": 0,
        }
        assert report_payload["summary"]["agent_name"] == "示例座席"
        assert len(outbound) == 1
        assert len(rows["ledgers"]) == 1
        assert rows["ledgers"][0].status == "succeeded"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_no_ticket_and_no_recording_are_orthogonal(monkeypatch) -> None:
    """无子单与无录音可同现：两条边界正交，报告取 interaction 顶 work_order 且录音为空。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    _apply_no_ticket_shape(payload)
    _clear_recording(payload)
    job_input = payload["jobs"][0]["input"]
    interaction = job_input["interaction"]
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.tickets == []
        assert job.recording is None
        assert job.call_id is None
        assert [step.status for step in rows["steps"]] == STEP_STATUSES_WITHOUT_RECORDING

        report = rows["report"]
        assert report is not None
        report_payload = report.payload
        summary = report_payload["summary"]
        assert "work_order_ticket" not in summary
        assert summary["agent_name"] == interaction["assigned_id"] == "agent-demo"
        assert summary["ticket_type"] == "Interaction"
        assert report_payload["work_order_detail"] == {"interaction": interaction}
        assert report_payload["work_order"]["external_ticket_id"] == job.interaction_id
        assert report_payload["work_order"]["ticket_id"] == job.interaction_id
        assert report_payload["work_order"]["agent_name"] == "agent-demo"
        assert report_payload["related_tickets"] == []
        assert report_payload["recording"] == {}
        assert report_payload["call_id"] is None
        assert report_payload["call_record"] == {
            "external_call_id": None,
            "agent_name": "agent-demo",
            "channel": "Phone",
            "duration_seconds": 0,
        }
        assert len(outbound) == 1
        assert len(rows["ledgers"]) == 1
        assert rows["ledgers"][0].status == "succeeded"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_idempotency_digest_ignores_recording_urls_and_json_layout(monkeypatch) -> None:
    """Q-03：同 job_id 重发时录音 url/oss_url 与 JSON 键序/空白变化不算换正文；其余字段变仍 409。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    payload["jobs"][0]["input"]["recording"]["oss_url"] = "https://oss.example.com/a.mp3"
    try:
        first = await _post_qc(_body(payload))
        assert first.status_code == 200
        assert first.headers.get("x-idempotent-replay") is None

        variant = _qc_batch_payload(job_id)
        variant_recording = variant["jobs"][0]["input"]["recording"]
        variant_recording["url"] = "https://storage.example.com/rotated.mp3"
        variant_recording["oss_url"] = "https://oss.example.com/rotated.mp3"
        reordered_body = json.dumps(variant, ensure_ascii=False, sort_keys=True, indent=2).encode()
        replayed = await _post_qc(reordered_body)
        assert replayed.status_code == 200
        assert replayed.headers.get("x-idempotent-replay") == "true"
        assert replayed.json() == first.json()

        rows = await _fetch_qc_rows(job_id)
        assert len(rows["steps"]) == len(VOICE_QC_STEPS)
        assert len(rows["ledgers"]) == 1
        assert len(outbound) == 1
        assert len(events) == 2

        changed = _qc_batch_payload(job_id)
        changed["jobs"][0]["input"]["recording"]["duration_sec"] = 61
        conflict = await _post_qc(_body(changed))
        assert conflict.status_code == 409
        error = conflict.json()["error"]
        assert error["code"] == contract_errors.IDEMPOTENCY_CONFLICT
        assert error["retryable"] is False
        assert job_id in error["message"]
        assert len(outbound) == 1
        assert len(events) == 2
    finally:
        await _cleanup_qc_jobs([job_id])


async def test_qc01_signature_failures_use_base_codes_messages_and_audit(
    monkeypatch,
) -> None:
    """验签五头各类失败：401 UNAUTHORIZED + 基座文案 + WWW-Authenticate，被拒请求照常进审计。"""
    captured = _capture_audits(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    body = _body(_qc_batch_payload(job_id))
    default_client = settings.CONTRACT_V1_CLIENT_ID

    def _headers(**overrides: Any) -> dict[str, str]:
        """按默认参数自签五头；用例改 secret / client / timestamp / nonce 制造各类失败。"""
        return build_signed_headers(
            overrides.get("secret", settings.CONTRACT_V1_SHARED_SECRET),
            client_id=overrides.get("client_id", default_client),
            method="POST",
            path=QC_BATCH_PATH,
            body=body,
            timestamp_ms=overrides.get("timestamp_ms"),
            nonce=overrides.get("nonce", f"sig-{uuid.uuid4().hex}"),
        )

    base = _headers()
    cases: list[tuple[dict[str, str], str, list[str], str | None, bool]] = []
    for missing_header in SIGNATURE_HEADERS:
        headers = {key: value for key, value in base.items() if key != missing_header}
        cases.append(
            (
                headers,
                f"缺少签名请求头：{missing_header}。",
                [name for name in SIGNATURE_HEADERS if name != missing_header],
                None if missing_header == HEADER_CLIENT_ID else default_client,
                missing_header != HEADER_TIMESTAMP,
            )
        )
    cases.extend(
        [
            (
                {},
                f"缺少签名请求头：{'、'.join(SIGNATURE_HEADERS)}。",
                [],
                None,
                False,
            ),
            (
                {**base, HEADER_VERSION: "v2"},
                "不支持的签名版本：v2（当前仅 v1）。",
                list(SIGNATURE_HEADERS),
                default_client,
                True,
            ),
            (
                _headers(client_id="other-client"),
                "客户端标识无效。",
                list(SIGNATURE_HEADERS),
                "other-client",
                True,
            ),
            (
                _headers(timestamp_ms=123),
                "时间戳须为 13 位 Unix 毫秒。",
                list(SIGNATURE_HEADERS),
                default_client,
                False,
            ),
            (
                _headers(timestamp_ms=now_ms() - 360_000),
                "请求时间戳超出允许窗口，请校准时钟后重新签名。",
                list(SIGNATURE_HEADERS),
                default_client,
                True,
            ),
            (
                _headers(nonce="short"),
                "nonce 须为 16–128 位字母、数字、下划线或连字符。",
                list(SIGNATURE_HEADERS),
                default_client,
                True,
            ),
            (
                _headers(secret="wrong-secret"),
                "服务签名认证失败，请检查签名、时间戳和 nonce。",
                list(SIGNATURE_HEADERS),
                default_client,
                True,
            ),
        ]
    )

    for headers, message, present, client_id, deviation_is_int in cases:
        before = len(captured)
        response = await call("POST", QC_BATCH_PATH, body=body, headers=headers)
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == 'HMAC realm="ai-service"'
        assert response.json() == {
            "error": {"code": "UNAUTHORIZED", "message": message, "retryable": False}
        }
        assert len(captured) == before + 1
        record = captured[-1]
        assert record["status"] == 1
        assert record["response_code"] == 401
        assert record["description"] == f"{QC01_SUMMARY} | {message}"
        assert record["response_json"] == {"error": message}
        assert record["request_path"] == QC_BATCH_PATH
        assert record["request_method"] == "POST"
        assert record["auth_mode"] == "hmac"
        assert record["client_id"] == client_id
        assert record["request_id"] is None
        check = record["security_check"]
        assert check["headers_present"] == present
        assert check["nonce_state"] == "not_checked"
        assert check["signature_result"] == "failed"
        assert check["signature_digest"] is None
        assert check["failure_code"] == "UNAUTHORIZED"
        if deviation_is_int:
            assert isinstance(check["timestamp_deviation_ms"], int)
        else:
            assert check["timestamp_deviation_ms"] is None


async def test_qc01_empty_shared_secret_returns_503_failure_closed(monkeypatch) -> None:
    """共享密钥留空：失败关闭，503 AUTHORIZATION_UNAVAILABLE（retryable=true、无 WWW-Authenticate）并留审计。"""
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", "")
    captured = _capture_audits(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    body = _body(_qc_batch_payload(job_id))
    headers = build_signed_headers(
        "unused-secret",
        client_id=settings.CONTRACT_V1_CLIENT_ID,
        method="POST",
        path=QC_BATCH_PATH,
        body=body,
        nonce=f"empty-{uuid.uuid4().hex}",
    )
    message = "服务端未配置 HMAC 共享密钥，暂不可用。"
    response = await call("POST", QC_BATCH_PATH, body=body, headers=headers)
    assert response.status_code == 503
    assert response.headers.get("www-authenticate") is None
    assert response.json() == {
        "error": {"code": "AUTHORIZATION_UNAVAILABLE", "message": message, "retryable": True}
    }
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{QC01_SUMMARY} | {message}"
    assert record["response_json"] == {"error": message}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == settings.CONTRACT_V1_CLIENT_ID
    check = record["security_check"]
    assert check["headers_present"] == list(SIGNATURE_HEADERS)
    assert check["nonce_state"] == "not_checked"
    assert check["signature_result"] == "skipped"
    assert check["signature_digest"] is None
    assert check["failure_code"] == "AUTHORIZATION_UNAVAILABLE"
    assert isinstance(check["timestamp_deviation_ms"], int)


@requires_db
async def test_qc01_nonce_replay_is_rejected_and_audited(monkeypatch) -> None:
    """同一 nonce 第二次到达：401 UNAUTHORIZED 拒绝并进审计（signature passed / nonce reused）。"""
    captured = _capture_audits(monkeypatch)
    client_id = settings.CONTRACT_V1_CLIENT_ID
    nonce = f"replay-{uuid.uuid4().hex}"
    body = b"{}"
    headers = build_signed_headers(
        settings.CONTRACT_V1_SHARED_SECRET,
        client_id=client_id,
        method="POST",
        path=QC_BATCH_PATH,
        body=body,
        nonce=nonce,
    )
    signature_digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]

    first = await call("POST", QC_BATCH_PATH, body=body, headers=headers)
    assert first.status_code == 400
    missing_key_message = "缺少幂等键 job_id，写操作必须携带。"
    assert first.json() == {
        "error": {"code": "INVALID_REQUEST", "message": missing_key_message, "retryable": False}
    }
    assert len(captured) == 1
    first_record = captured[0]
    assert first_record["status"] == 1
    assert first_record["response_code"] == 400
    assert first_record["description"] == f"{QC01_SUMMARY} | {missing_key_message}"
    assert first_record["username"] == f"client:{client_id}"
    assert first_record["client_id"] == client_id
    first_check = first_record["security_check"]
    assert first_check["headers_present"] == list(SIGNATURE_HEADERS)
    assert first_check["signature_result"] == "passed"
    assert first_check["nonce_state"] == "first_use"
    assert first_check["signature_digest"] == signature_digest
    assert first_check["failure_code"] == "INVALID_REQUEST"
    assert isinstance(first_check["timestamp_deviation_ms"], int)

    replayed = await call("POST", QC_BATCH_PATH, body=body, headers=headers)
    nonce_message = "nonce 已使用（疑似重放请求），请重新生成。"
    assert replayed.status_code == 401
    assert replayed.headers.get("www-authenticate") == 'HMAC realm="ai-service"'
    assert replayed.json() == {
        "error": {"code": "UNAUTHORIZED", "message": nonce_message, "retryable": False}
    }
    assert len(captured) == 2
    second_record = captured[1]
    assert second_record["status"] == 1
    assert second_record["response_code"] == 401
    assert second_record["description"] == f"{QC01_SUMMARY} | {nonce_message}"
    assert second_record["client_id"] == client_id
    second_check = second_record["security_check"]
    assert second_check["headers_present"] == list(SIGNATURE_HEADERS)
    assert second_check["signature_result"] == "passed"
    assert second_check["nonce_state"] == "reused"
    assert second_check["signature_digest"] == signature_digest
    assert second_check["failure_code"] == "UNAUTHORIZED"
    assert isinstance(second_check["timestamp_deviation_ms"], int)


@requires_db
async def test_qc01_success_request_audit_contains_security_check(monkeypatch) -> None:
    """成功请求的审计记录：完整出入参 + 六键 security_check + 操作人回填为 client:...。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    captured = _capture_audits(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    body = _body(payload)
    client_id = settings.CONTRACT_V1_CLIENT_ID
    nonce = f"audit-{uuid.uuid4().hex}"
    headers = build_signed_headers(
        settings.CONTRACT_V1_SHARED_SECRET,
        client_id=client_id,
        method="POST",
        path=QC_BATCH_PATH,
        body=body,
        nonce=nonce,
    )
    try:
        response = await call("POST", QC_BATCH_PATH, body=body, headers=headers)
        assert response.status_code == 200
        assert response.headers.get("x-idempotent-replay") is None

        assert len(captured) == 1
        record = captured[0]
        assert record["status"] == 0
        assert record["response_code"] == 200
        assert record["description"] == QC01_SUMMARY
        assert record["request_path"] == QC_BATCH_PATH
        assert record["request_method"] == "POST"
        assert record["request_query"] is None
        assert record["response_json"] == {
            "code": 200,
            "message": "success",
            "data": {"accepted": 1, "rejected": []},
        }
        assert record["request_payload"] == {"body": payload}
        assert record["auth_mode"] == "hmac"
        assert record["client_id"] == client_id
        assert record["username"] == f"client:{client_id}"
        assert record["request_id"] is None
        check = record["security_check"]
        assert check["headers_present"] == list(SIGNATURE_HEADERS)
        assert check["signature_result"] == "passed"
        assert check["nonce_state"] == "first_use"
        assert check["signature_digest"] == (
            headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]
        )
        assert check["failure_code"] is None
        assert isinstance(check["timestamp_deviation_ms"], int)
        assert len(outbound) == 1
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc01_invalid_payload_returns_400_and_releases_idempotency(monkeypatch) -> None:
    """参数错误走基座 400 INVALID_REQUEST；校验失败释放幂等预约，同一 job_id 可重试成功。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    captured = _capture_audits(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    empty_jobs_body = _body({"batch_id": "batch-empty", "callback_url": CALLBACK_URL, "jobs": []})
    try:
        empty = await _post_qc(empty_jobs_body)
        assert empty.status_code == 400
        missing_key_message = "缺少幂等键 job_id，写操作必须携带。"
        assert empty.json() == {
            "error": {"code": "INVALID_REQUEST", "message": missing_key_message, "retryable": False}
        }
        assert captured[-1]["status"] == 1
        assert captured[-1]["response_code"] == 400
        assert captured[-1]["response_json"] == {"error": missing_key_message}
        assert captured[-1]["security_check"]["signature_result"] == "passed"
        assert captured[-1]["security_check"]["nonce_state"] == "first_use"
        assert captured[-1]["security_check"]["failure_code"] == "INVALID_REQUEST"

        bad_payload = _qc_batch_payload(job_id)
        bad_payload["jobs"][0]["input"]["schema_version"] = "2.0"
        bad = await _post_qc(_body(bad_payload))
        assert bad.status_code == 400
        bad_body = bad.json()
        assert set(bad_body) == {"error"}
        bad_error = bad_body["error"]
        assert bad_error["code"] == "INVALID_REQUEST"
        assert bad_error["retryable"] is False
        assert bad_error["message"].startswith("jobs.0.input.schema_version 无效：")
        bad_record = captured[-1]
        assert bad_record["status"] == 1
        assert bad_record["response_code"] == 400
        assert bad_record["security_check"]["signature_result"] == "passed"
        assert bad_record["security_check"]["nonce_state"] == "first_use"
        assert bad_record["security_check"]["failure_code"] == "INVALID_REQUEST"

        retried = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert retried.status_code == 200
        assert retried.headers.get("x-idempotent-replay") is None
        assert retried.json()["data"] == {"accepted": 1, "rejected": []}
        assert len(captured) == 3
        assert captured[-1]["status"] == 0
        assert captured[-1]["security_check"]["failure_code"] is None
        rows = await _fetch_qc_rows(job_id)
        assert rows["job"] is not None and rows["job"].status == "succeeded"
        assert len(rows["steps"]) == len(VOICE_QC_STEPS)
        assert len(outbound) == 1
    finally:
        await _cleanup_qc_jobs([job_id])
