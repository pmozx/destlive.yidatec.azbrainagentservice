"""语音质检 qc01–qc07 穿线测试（受理 / 选版 / 判定 / 回调 / 恢复 / 试跑）。

三条接缝各就各位，断言只打外部可见形状与落库行：

- **S1**：自签五头在进程内打 ``POST /v1/qc/jobs/batch``（验签 / 幂等 / 后台流水线全走真实现）；
- **S2**：``gsi_contract.build_http_client`` 换成 ``httpx.MockTransport``，记录出站请求（含签名头），
  分流 qc04 规则目录（GET）与 qc03 回调（POST）；
- **S3**：``qc-rule-judge`` 场景换成夹具发布版，记录取场景与 ``{{language}}`` 渲染入参。
"""

import asyncio
import copy
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.core import router_class
from app.core.agents import (
    PURPOSE_QC_REPORT_SUMMARY,
    PURPOSE_QC_RULE_JUDGE,
    SCENE_QC_REPORT_SUMMARY,
    SceneAssets,
    build_profile,
)
from app.core.clients import gsi_contract
from app.core.clients.asr import AsrResult
from app.core.clients.download import DownloadError, DownloadInfo
from app.core.exceptions import CustomException
from app.core.logger import logger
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
from app.modules.voice.qc_job import recording as recording_module
from app.modules.voice.qc_job import report_summary as report_summary_module
from app.modules.voice.qc_job import rule_catalog as rule_catalog_module
from app.modules.voice.qc_job import rule_judge as rule_judge_module
from app.modules.voice.qc_job import runner as runner_module
from app.modules.voice.qc_step.model import VOICE_QC_STEPS
from app.modules_api.base import errors as contract_errors
from app.modules_api.voice.qc import service as qc_api_service_module

from tests.support import call, requires_db

QC_BATCH_PATH = "/v1/qc/jobs/batch"
CALLBACK_URL = "https://gsi.example.com/gsi-test-api/internal/ai/qc-callback"
CATALOG_URL = "https://gsi.example.com/gsi-test-api/internal/ai/qc-rules"
RULE_CATALOG_UNAVAILABLE_MESSAGE = "规则目录暂不可用，请稍后重试"
REJECT_TICKET_DATA_INCONSISTENT = (
    "TICKET_DATA_INCONSISTENT：多子单的处理人、业务团队或 release_id 不一致，无法合并质检"
)
REJECT_INTERACTION_CLOSE_TIME_MISSING = (
    "INTERACTION_CLOSE_TIME_MISSING：无子单且 interaction.close_time 缺失，无法选版"
)
QC01_SUMMARY = "qc01 批量提交语音质检任务"
#: 有录音时八步全部成功（录音拉取与 ASR 转写都真实执行）
STEP_STATUSES_WITH_RECORDING = [
    "succeeded",
    "succeeded",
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


def _signed_headers(
    method: str, path: str, *, query: str = "", body: bytes = b""
) -> dict[str, str]:
    """每次单发一个新 nonce：幂等回放用例必须绕过「nonce 重放」这层拒绝。"""
    return build_signed_headers(
        settings.CONTRACT_V1_SHARED_SECRET,
        client_id=settings.CONTRACT_V1_CLIENT_ID,
        method=method,
        path=path,
        query=query,
        body=body,
        nonce=f"qc-{uuid.uuid4().hex}",
    )


async def _post_qc(body: bytes) -> httpx.Response:
    """S1：带五头签名打 qc01。"""
    return await call(
        "POST", QC_BATCH_PATH, body=body, headers=_signed_headers("POST", QC_BATCH_PATH, body=body)
    )


def _sample_rules(version_no: str) -> list[dict[str, Any]]:
    """按 v3 目录样例构造三类规则（fixed 30 + custom 30 + ai 40 = 100）。"""
    return [
        {
            "rule_id": "rule-fixed-demo",
            "version_no": version_no,
            "name": "固定规则示例",
            "kind": "fixed",
            "category_id": "cat-demo",
            "scenarios": ["Incident"],
            "max_score": 30,
            "config": {
                "kind": "fixed",
                "team_id": 5,
                "category": "cat-demo",
                "name": "固定规则示例",
                "scenarios": ["Incident"],
                "thresholds": {"improve": 60, "pass": 70},
                "groups": [],
            },
        },
        {
            "rule_id": "rule-custom-demo",
            "version_no": version_no,
            "name": "自主规则示例",
            "kind": "custom",
            "category_id": "cat-demo",
            "scenarios": ["Incident"],
            "max_score": 30,
            "config": {
                "kind": "custom",
                "team_id": 5,
                "category": "cat-demo",
                "name": "自主规则示例",
                "scenarios": ["Incident"],
                "thresholds": {"improve": 60, "pass": 70},
                "path": {"channel": "Phone", "target": "工单", "field": ["short_description"]},
                "content": "检查标题是否包含问题对象。",
            },
        },
        {
            "rule_id": "rule-ai-demo",
            "version_no": version_no,
            "name": "AI自定义规则示例",
            "kind": "ai",
            "category_id": "cat-demo",
            "scenarios": ["Incident"],
            "max_score": 40,
            "config": {
                "kind": "ai",
                "team_id": 5,
                "category": "cat-demo",
                "name": "AI自定义规则示例",
                "scenarios": ["Incident"],
                "thresholds": {"improve": 60, "pass": 70},
                "dataScope": ["工单全部字段", "通话转录"],
                "prompt": "检查座席是否核实问题已解决。",
            },
        },
    ]


def _rule_catalog(
    *,
    legacy_version: str = "V1.0",
    latest_version: str = "V2.0",
    generated_at: str = "2026-11-25T15:00:00",
) -> dict[str, Any]:
    """按 v3「规则全量查询返回示例_三类规则.json」构造目录（旧发布 1 / 新发布 101）。"""
    return {
        "schema_version": "4.0",
        "scoring_model": "category_rule",
        "score_owner": "ai",
        "time_basis": "ticket_close_time",
        "source": "category_releases",
        "generated_at": generated_at,
        "thresholds": {"improve": 60, "pass": 70},
        "teams": [
            {
                "bus_team_id": 5,
                "team_name": "示例团队",
                "status": "1",
                "categories": [
                    {
                        "category_id": "cat-demo",
                        "name": "服务规范",
                        "releases": [
                            {
                                "category_id": "cat-demo",
                                "name": "服务规范",
                                "weight": 100,
                                "pass_score": 70,
                                "max_score": 100,
                                "release_id": "101",
                                "version_no": 2,
                                "effective_at": "2026-11-20T09:00:00",
                                "rules": _sample_rules(latest_version),
                            },
                            {
                                "category_id": "cat-demo",
                                "name": "服务规范",
                                "weight": 100,
                                "pass_score": 70,
                                "max_score": 100,
                                "release_id": "1",
                                "version_no": 1,
                                "effective_at": "2026-11-01T09:00:00",
                                "rules": _sample_rules(legacy_version),
                            },
                        ],
                    }
                ],
            }
        ],
    }


def _catalog_requests(outbound: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """筛出 qc04 规则目录拉取请求（GET /internal/ai/qc-rules）。"""
    return [sent for sent in outbound if sent["method"] == "GET"]


def _callback_requests(
    outbound: list[dict[str, Any]],
    *,
    status: str | None = None,
    job_id: str | None = None,
) -> list[dict[str, Any]]:
    """筛出 qc03 结果回调请求（POST），可按 status / job_id 过滤正文。"""
    requests = [sent for sent in outbound if sent["method"] == "POST"]
    if status is not None:
        requests = [sent for sent in requests if (sent["body"] or {}).get("status") == status]
    if job_id is not None:
        requests = [sent for sent in requests if (sent["body"] or {}).get("job_id") == job_id]
    return requests


def _ledger_kinds(rows: dict[str, Any]) -> list[tuple[str, str, int]]:
    """台账三元组摘要（回调类型 / 状态 / attempt），便于断言多行回调时序。"""
    return [(row.callback_kind, row.status, row.attempt) for row in rows["ledgers"]]


def _stub_gsi_contract(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rule_catalog: dict[str, Any] | list[dict[str, Any]] | None = None,
    rule_responses: list[httpx.Response] | None = None,
    callback_responses: list[httpx.Response | Exception] | None = None,
) -> list[dict[str, Any]]:
    """S2：把出站客户端换成假传输层，分流 qc04 目录与 qc03 回调并记录全部请求。

    Args:
        monkeypatch: pytest monkeypatch，用于替换出站配置与 HTTP 客户端工厂。
        rule_catalog: qc04 响应 data；传目录列表时按调用次取第 N 份（末份重复），缺省用夹具目录。
        rule_responses: qc04 逐次响应序列（模拟 5xx / 外层非 200 码），耗尽后回落夹具目录。
        callback_responses: qc03 回调逐次响应或异常实例序列，耗尽后回 200。

    Returns:
        list[dict[str, Any]]: 出站请求记录（方法 / URL / 归一化头 / 解析后的正文 / 原始字节）。
    """
    outbound: list[dict[str, Any]] = []
    rule_catalog_module.reset_rule_catalog_cache()
    if isinstance(rule_catalog, list):
        catalogs = list(rule_catalog)
    elif isinstance(rule_catalog, dict):
        catalogs = [rule_catalog]
    else:
        catalogs = [_rule_catalog()]
    pending_responses = list(rule_responses or [])
    pending_callbacks = list(callback_responses or [])
    catalog_calls = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        """收集出站请求；GET qc-rules 按配置回目录或故障，其余按 callback_responses 队列回放。"""
        content = request.content.decode("utf-8") if request.content else ""
        outbound.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {key.lower(): value for key, value in request.headers.items()},
                "body": json.loads(content) if content else None,
                "raw": request.content,
            }
        )
        if request.method == "GET" and request.url.path.endswith(gsi_contract.QC_RULES_PATH):
            if pending_responses:
                return pending_responses.pop(0)
            index = min(catalog_calls["count"], len(catalogs) - 1)
            catalog_calls["count"] += 1
            return httpx.Response(
                200,
                json={"code": 200, "msg": "操作成功", "data": copy.deepcopy(catalogs[index])},
            )
        if pending_callbacks:
            preset = pending_callbacks.pop(0)
            if isinstance(preset, Exception):
                raise preset
            return preset
        return httpx.Response(200, json={"code": 200, "message": "success"})

    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", "unit-test-gsi-secret")
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", "ai-service")
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", "https://gsi.example.com/gsi-test-api")
    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return outbound


def _capture_backoff_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """把终态回调退避等待替换为收集器：断言等待秒数序列，不做真实 sleep。"""
    waits: list[float] = []

    async def _record(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(runner_module, "wait_callback_backoff", _record)
    return waits


class _SceneEvents(list):
    """场景事件列表：额外挂载模型调用记录，列表相等断言保持不变。"""

    def __init__(self) -> None:
        super().__init__()
        self.llm_calls: list[dict[str, Any]] = []
        self.summary_calls: list[dict[str, Any]] = []


DEFAULT_LLM_JUDGEMENT: dict[str, Any] = {
    "status": "scored",
    "raw_score": 100.0,
    "reason": "规则判定通过",
    "evidence": [],
}

#: 报告摘要模型替身的默认结构化草稿（单子单 + 一条 ticket 范围一致性检查）
DEFAULT_REPORT_SUMMARY_DRAFT: dict[str, Any] = {
    "ai_summary": "本通问题已解决，座席确认网络恢复并致谢。",
    "improvement_advice": "结束前确认用户可正常使用并记录恢复时间。",
    "related_tickets": [
        {"number": "INC-DEMO-001", "ai_summary": "用户 VPN 连接异常，重建连接后恢复。"}
    ],
    "risks": [],
    "ticket_consistency": {"status": "consistent", "summary": "工单记录与通话处理过程一致"},
    "consistency_checks": [
        {
            "id": "check-demo",
            "name": "解决方案一致性",
            "score": 100.0,
            "result": "一致",
            "remark": "工单处理记录与解决方案一致",
            "scope": "ticket",
        }
    ],
}

#: 默认草稿经 ``generate_report_summary`` 归一化后写进报告的检查条目
DEFAULT_REPORT_SUMMARY_CHECK: dict[str, Any] = {
    "id": "check-demo",
    "name": "解决方案一致性",
    "score": 100.0,
    "result": "一致",
    "remark": "工单处理记录与解决方案一致",
    "scope": "ticket",
    "source": "ai",
}


#: 夹具 MP3 字节：``ID3`` 文件头命中录音魔数白名单
FIXTURE_MP3_BYTES = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 16
DEFAULT_TRANSCRIPT = "通话转写内容"


class _FakeAsrClient:
    """替身语音识别客户端：记录调用并按配置返回固定文本或抛异常。"""

    def __init__(self, *, transcript: str = DEFAULT_TRANSCRIPT, error: Exception | None = None) -> None:
        self.transcript = transcript
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def transcribe(
        self, audio: Any, *, filename: str | None = None, content_type: str | None = None
    ) -> AsrResult:
        """记录本次转写入参并返回预置文本（或抛预置异常）。"""
        self.calls.append({"audio": audio, "filename": filename, "content_type": content_type})
        if self.error is not None:
            raise self.error
        return AsrResult(text=self.transcript)

    async def aclose(self) -> None:
        """标记客户端已关闭（流水线不负责关停单例）。"""
        self.closed = True


def _stub_recording(
    monkeypatch: pytest.MonkeyPatch,
    *,
    transcript: str = DEFAULT_TRANSCRIPT,
    download_error: Exception | None = None,
    asr_error: Exception | None = None,
    content_type: str = "audio/mpeg",
    payload: bytes = FIXTURE_MP3_BYTES,
) -> _FakeAsrClient:
    """录音下载与 ASR 桩：下载写合法 MP3 临时文件，转写返回固定文本，可按用例注入失败。"""
    client = _FakeAsrClient(transcript=transcript, error=asr_error)

    async def _fake_download_to_file(
        url: str, *, max_bytes: int, dest_path: Path, timeout: float | None = None
    ) -> DownloadInfo:
        """写出夹具 MP3 字节并返回实拉字节数与 Content-Type。"""
        if download_error is not None:
            raise download_error
        dest_path.write_bytes(payload)
        return DownloadInfo(size_bytes=len(payload), content_type=content_type)

    monkeypatch.setattr(recording_module, "download_to_file", _fake_download_to_file)
    monkeypatch.setattr(recording_module, "get_asr_client", lambda: client)
    return client


def _recording_download_spy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    payload: bytes = FIXTURE_MP3_BYTES,
    error: Exception | None = None,
) -> list[Path]:
    """替换录音下载：记录临时文件落盘路径并写入夹具字节，或按用例直接抛错。"""
    paths: list[Path] = []

    async def _download(
        url: str, *, max_bytes: int, dest_path: Path, timeout: float | None = None
    ) -> DownloadInfo:
        """记录临时文件路径：无错误时写入 MP3 字节并返回元信息。"""
        paths.append(dest_path)
        if error is not None:
            raise error
        dest_path.write_bytes(payload)
        return DownloadInfo(size_bytes=len(payload), content_type="audio/mpeg")

    monkeypatch.setattr(recording_module, "download_to_file", _download)
    return paths


def _stub_qc_scene(
    monkeypatch: pytest.MonkeyPatch,
    *,
    judgements: list[Any] | None = None,
    summaries: list[Any] | None = None,
    summary_scene_error: Exception | None = None,
    summary_render_error: Exception | None = None,
    template_version: int = 2,
    transcript: str = DEFAULT_TRANSCRIPT,
) -> _SceneEvents:
    """S3：把 qc-rule-judge / qc-report-summary 场景、模型调用与录音下载/ASR 都换成夹具。"""
    events = _SceneEvents()
    events.asr_client = _stub_recording(monkeypatch, transcript=transcript)
    pending = list(judgements or [])
    summary_pending = list(summaries or [])

    class _SpyTemplate:
        """模板替身：记录每轮传入的变量覆盖，正文给可识别短文本或按用例抛错。"""

        def __init__(
            self,
            *,
            name: str = "qc-rule-judge",
            version: int = template_version,
            body: str = "规则判定骨架",
            error: Exception | None = None,
        ) -> None:
            self.name = name
            self.version = version
            self.body = body
            self.error = error

        def render(self, overrides: dict[str, Any] | None = None) -> str:
            """记录本轮覆盖变量并返回骨架短文本（或按用例抛错）。"""
            events.append({"render": dict(overrides or {})})
            if self.error is not None:
                raise self.error
            return self.body

    class _Runtime:
        """运行时替身：qc-rule-judge 与 qc-report-summary 出夹具资产，摘要场景可按用例抛错。"""

        async def scene(self, scene_key: str) -> SceneAssets:
            """记录取用的场景键并返回对应场景的夹具资产。"""
            events.append({"scene": scene_key})
            if scene_key == SCENE_QC_REPORT_SUMMARY:
                if summary_scene_error is not None:
                    raise summary_scene_error
                return SceneAssets(
                    key=scene_key,
                    purpose=PURPOSE_QC_REPORT_SUMMARY,
                    graph=False,
                    template=_SpyTemplate(
                        name=SCENE_QC_REPORT_SUMMARY,
                        version=1,
                        body="报告摘要骨架",
                        error=summary_render_error,
                    ),
                    profile=build_profile(PURPOSE_QC_REPORT_SUMMARY, key="default", model="default"),
                    model_key="default",
                )
            return SceneAssets(
                key=scene_key,
                purpose=PURPOSE_QC_RULE_JUDGE,
                graph=False,
                template=_SpyTemplate(),
                profile=build_profile(PURPOSE_QC_RULE_JUDGE, key="default", model="default"),
                model_key="default",
            )

    class _FakeStructuredModel:
        """结构化模型替身：记录 schema 与消息，按队列返回判定/摘要或抛异常。"""

        def __init__(self, schema: Any) -> None:
            self.schema = schema

        async def ainvoke(self, messages: list[Any]) -> Any:
            """按 schema 分流：规则判定入 llm_calls，报告摘要入 summary_calls，各取预置结果。"""
            if self.schema is report_summary_module.ReportSummaryDraft:
                events.summary_calls.append({"schema": self.schema, "messages": messages})
                item = (
                    summary_pending.pop(0)
                    if summary_pending
                    else copy.deepcopy(DEFAULT_REPORT_SUMMARY_DRAFT)
                )
            else:
                events.llm_calls.append({"schema": self.schema, "messages": messages})
                item = pending.pop(0) if pending else DEFAULT_LLM_JUDGEMENT
            if isinstance(item, Exception):
                raise item
            if callable(item):
                outcome = item(messages)
                if asyncio.iscoroutine(outcome):
                    return await outcome
                return outcome
            return item

    class _FakeChatModel:
        """对话模型替身：with_structured_output 返回结构化替身。"""

        def with_structured_output(self, schema: Any) -> _FakeStructuredModel:
            """绑定目标 schema 并返回单次调用替身。"""
            return _FakeStructuredModel(schema)

    class _FakeLlmClient:
        """模型调用面替身：不读档案直接给假模型。"""

        def chat_model(self, profile: Any, *, overrides: Any = None, check_verdict: bool = True) -> _FakeChatModel:
            """忽略档案参数返回假模型。"""
            return _FakeChatModel()

    monkeypatch.setattr(rule_judge_module, "get_llm_client", lambda: _FakeLlmClient())
    monkeypatch.setattr(report_summary_module, "get_llm_client", lambda: _FakeLlmClient())
    monkeypatch.setattr(runner_module, "get_agent_runtime", lambda: _Runtime())
    monkeypatch.setattr(qc_api_service_module, "get_agent_runtime", lambda: _Runtime())
    return events


async def _cleanup_qc_jobs(job_ids: list[str], *extra_biz_ids: str) -> None:
    """清掉五张任务相关表与幂等台账（含 event/request 域额外 biz_id），避免用例互相污染。"""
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
            delete(SystemIdempotencyModel).where(
                SystemIdempotencyModel.biz_id.in_([*job_ids, *extra_biz_ids])
            )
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
        assert job.transcript == DEFAULT_TRANSCRIPT
        assert job.rule_release_id == "categories:1"
        snapshot = job.rule_set_snapshot
        assert snapshot["schema_version"] == "4.0"
        assert snapshot["scoring_model"] == "category_rule"
        assert snapshot["score_owner"] == "ai"
        assert snapshot["team_id"] == 5
        assert snapshot["team_name"] == "示例团队"
        assert snapshot["release_id"] == "categories:1"
        assert snapshot["source"] == "category_releases"
        assert snapshot["time_basis"] == "ticket_close_time"
        assert snapshot["thresholds"] == {"improve": 60, "pass": 70}
        assert [rule["rule_id"] for rule in snapshot["rules"]] == [
            "rule-fixed-demo",
            "rule-custom-demo",
            "rule-ai-demo",
        ]
        assert snapshot["rule_version_map"] == {
            "rule-fixed-demo": "V1.0",
            "rule-custom-demo": "V1.0",
            "rule-ai-demo": "V1.0",
        }
        assert len(snapshot["categories"]) == 1
        frozen_category = snapshot["categories"][0]
        assert frozen_category["category_id"] == "cat-demo"
        assert frozen_category["name"] == "服务规范"
        assert frozen_category["weight"] == 100
        assert frozen_category["pass_score"] == 70
        assert frozen_category["max_score"] == 100
        assert frozen_category["release_id"] == "1"
        assert frozen_category["version_no"] == 1
        assert [rule["rule_id"] for rule in frozen_category["rules"]] == [
            "rule-fixed-demo",
            "rule-custom-demo",
            "rule-ai-demo",
        ]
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
        assert [step.status for step in steps] == STEP_STATUSES_WITH_RECORDING
        assert steps[0].output == {
            "call_id": "call-demo",
            "format": "mp3",
            "duration_sec": 60,
            "size_bytes": len(FIXTURE_MP3_BYTES),
            "storage_type": "obs",
        }
        assert steps[1].output == {
            "transcript_chars": len(DEFAULT_TRANSCRIPT),
            "source": "asr",
        }
        assert steps[2].output == {
            "generated_at": "2026-11-25T15:00:00",
            "source": "qc04",
            "team_count": 1,
        }
        assert steps[3].output == {
            "category_count": 1,
            "release_id": "categories:1",
            "rule_count": 3,
            "source": "category_releases",
        }
        judge_output = steps[4].output
        assert judge_output["template"] == "qc-rule-judge@v2"
        assert [item["rule_id"] for item in judge_output["rule_results"]] == [
            "rule-fixed-demo",
            "rule-custom-demo",
            "rule-ai-demo",
        ]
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
        assert len(result.rule_results) == 3
        assert result.rule_results[0]["rule_id"] == "rule-fixed-demo"
        assert result.rule_results[0]["awarded_score"] == 30.0
        assert result.rule_results[0]["deduction"] == 0.0
        assert result.rule_results[0]["passed"] is True
        assert result.rule_results[0]["evidence"] == []
        assert result.category_results == [
            {
                "category_id": "cat-demo",
                "score": 100.0,
                "passed": True,
                "reason": "规则整体执行较好",
                "status": "scored",
            }
        ]
        assert result.summary["work_order_ticket"] == "INC-DEMO-001"
        assert result.summary["agent_name"] == "示例座席"
        assert result.summary["team_name"] == "示例团队"
        assert result.summary["channel"] == "Phone"
        assert result.summary["ticket_type"] == "Incident"
        assert result.summary["ai_summary"] == DEFAULT_REPORT_SUMMARY_DRAFT["ai_summary"]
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
        assert report_payload["consistency_checks"] == [DEFAULT_REPORT_SUMMARY_CHECK]
        assert report_payload["improvement_advice"] == DEFAULT_REPORT_SUMMARY_DRAFT["improvement_advice"]
        scoring = report_payload["scoring"]
        assert scoring["status"] == "scored"
        assert scoring["total_score"] == 100.0
        assert scoring["ai_score"] == 100.0
        assert scoring["final_grade"] == "优秀"
        assert scoring["dimension_scores"] == {"服务规范": 100.0}
        assert scoring["risks"] == []
        assert report_payload["category_results"] == result.category_results
        assert report_payload["rule_results"] == result.rule_results
        assert report_payload["related_tickets"][0]["number"] == "INC-DEMO-001"
        assert report_payload["related_tickets"][0]["ai_summary"] == (
            DEFAULT_REPORT_SUMMARY_DRAFT["related_tickets"][0]["ai_summary"]
        )
        assert scoring["knowledge_consistency"] == {
            "status": "insufficient",
            "summary": "未接入授权知识检索，无法核对知识一致性",
        }
        assert scoring["ticket_consistency"] == DEFAULT_REPORT_SUMMARY_DRAFT["ticket_consistency"]

        # 回调台账：accepted / running / succeeded 三行（attempt 每 job 全局递增），终行含全量请求正文与响应投影
        ledgers = rows["ledgers"]
        assert len(ledgers) == 3
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]
        ledger = ledgers[-1]
        assert ledger.status == "succeeded"
        assert ledger.callback_kind == "succeeded"
        assert ledger.attempt == 3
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

        # S2：accepted / running 进度回调 → 拉 qc04 规则目录 → 终态回调，共四笔且都带签名头
        assert len(outbound) == 4
        assert [item["body"]["status"] for item in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "succeeded",
        ]
        catalog_sent = _catalog_requests(outbound)[0]
        assert catalog_sent["url"] == CATALOG_URL
        assert catalog_sent["body"] is None
        for header in (
            HEADER_VERSION,
            HEADER_CLIENT_ID,
            HEADER_TIMESTAMP,
            HEADER_NONCE,
            HEADER_SIGNATURE,
        ):
            assert header.lower() in catalog_sent["headers"]
        assert catalog_sent["headers"][HEADER_VERSION.lower()] == SIGNATURE_VERSION
        assert catalog_sent["headers"][HEADER_CLIENT_ID.lower()] == "ai-service"
        assert len(catalog_sent["headers"][HEADER_SIGNATURE.lower()]) == 64
        sent = _callback_requests(outbound, status="succeeded")[0]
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

        # S3：规则判定与报告摘要走场景注入缝，按 options.language 重渲染模板
        assert events == [
            {"scene": "qc-rule-judge"},
            {"render": {"language": "zh-CN"}},
            {"scene": "qc-report-summary"},
            {"render": {"language": "zh-CN"}},
        ]
        assert len(events.summary_calls) == 1
        assert len(events.llm_calls) == 2
        custom_call, ai_call = events.llm_calls
        summary_call = events.summary_calls[0]
        assert summary_call["schema"] is report_summary_module.ReportSummaryDraft
        assert summary_call["messages"][0].content == "报告摘要骨架"
        summary_payload = json.loads(summary_call["messages"][1].content)
        assert set(summary_payload) == {
            "interaction",
            "tickets",
            "transcript",
            "recording",
            "rule_results",
            "scoring",
        }
        assert summary_payload["interaction"]["ticket_id"] == "IMS-DEMO-001"
        assert summary_payload["transcript"] == DEFAULT_TRANSCRIPT
        assert summary_payload["rule_results"][0]["name"] == "固定规则示例"
        assert summary_payload["scoring"]["status"] == "scored"
        assert custom_call["schema"] is rule_judge_module.RuleJudgement
        assert custom_call["messages"][0].content == "规则判定骨架"
        custom_payload = json.loads(custom_call["messages"][1].content)
        assert custom_payload["rule"]["rule_id"] == "rule-custom-demo"
        assert custom_payload["rule"]["content"] == "检查标题是否包含问题对象。"
        assert custom_payload["materials"] == {"fields": {"short_description": "VPN连接异常"}}
        ai_payload = json.loads(ai_call["messages"][1].content)
        assert ai_payload["rule"]["rule_id"] == "rule-ai-demo"
        assert ai_payload["rule"]["dataScope"] == ["工单全部字段", "通话转录"]
        assert "transcript" in ai_payload["materials"]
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
        assert len(rows["ledgers"]) == 3
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(events) == 4

        changed = _qc_batch_payload(job_id)
        changed["jobs"][0]["input"]["tickets"][0]["short_description"] = "VPN 连接抖动"
        conflict = await _post_qc(_body(changed))
        assert conflict.status_code == 409
        error = conflict.json()["error"]
        assert error["code"] == contract_errors.IDEMPOTENCY_CONFLICT
        assert error["retryable"] is False
        assert job_id in error["message"]
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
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

    真实选版基准落到 interaction.close_time 的查目录逻辑由票 04 qc04 用例覆盖，本用例锁定受理与字段保全。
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
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(rows["ledgers"]) == 3
        assert rows["ledgers"][-1].status == "succeeded"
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
            assert len(rows["ledgers"]) == 3
            assert rows["ledgers"][-1].status == "succeeded"
        assert len(_catalog_requests(outbound)) == 1
        assert [sent["body"]["job_id"] for sent in _callback_requests(outbound, status="succeeded")] == [
            good_job_1,
            good_job_2,
        ]
        assert len(events) == 8

        replayed = await _post_qc(body)
        assert replayed.status_code == 200
        assert replayed.headers.get("x-idempotent-replay") == "true"
        assert replayed.json() == expected_receipt
        assert len(_catalog_requests(outbound)) == 1
        assert [sent["body"]["job_id"] for sent in _callback_requests(outbound, status="succeeded")] == [
            good_job_1,
            good_job_2,
        ]
        assert len(events) == 8
        for job_id in (good_job_1, good_job_2):
            rows = await _fetch_qc_rows(job_id)
            assert len(rows["steps"]) == len(VOICE_QC_STEPS)
            assert len(rows["ledgers"]) == 3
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
        assert steps[1].error_message == "无可用录音与转写文本，跳过转写。"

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
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(rows["ledgers"]) == 3
        assert rows["ledgers"][-1].status == "succeeded"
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
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(rows["ledgers"]) == 3
        assert rows["ledgers"][-1].status == "succeeded"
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
        assert len(rows["ledgers"]) == 3
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(events) == 4

        changed = _qc_batch_payload(job_id)
        changed["jobs"][0]["input"]["recording"]["duration_sec"] = 61
        conflict = await _post_qc(_body(changed))
        assert conflict.status_code == 409
        error = conflict.json()["error"]
        assert error["code"] == contract_errors.IDEMPOTENCY_CONFLICT
        assert error["retryable"] is False
        assert job_id in error["message"]
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
        assert len(events) == 4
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
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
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
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 3
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_batch_jobs_share_catalog_snapshot_and_ttl_expiry_refreshes(monkeypatch) -> None:
    """S2：窗口内同批任务共享一次 qc04；TTL 失效后下拉新目录并冻结进新任务快照。"""
    catalog_v1 = _rule_catalog()
    catalog_v2 = _rule_catalog(legacy_version="V9.0", generated_at="2026-11-25T15:05:00")
    outbound = _stub_gsi_contract(monkeypatch, rule_catalog=[catalog_v1, catalog_v2])
    _stub_qc_scene(monkeypatch)
    job_1 = f"qc-{uuid.uuid4().hex[:12]}"
    job_2 = f"qc-{uuid.uuid4().hex[:12]}"
    job_3 = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_batch_payload(job_1, job_2)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 2, "rejected": []}
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound)) == 6
        for job_id in (job_1, job_2):
            rows = await _fetch_qc_rows(job_id)
            job = rows["job"]
            assert job is not None and job.status == "succeeded"
            snapshot = job.rule_set_snapshot
            assert snapshot["release_id"] == "categories:1"
            assert snapshot["rule_version_map"]["rule-fixed-demo"] == "V1.0"
            assert rows["report"].payload["rule_release_id"] == "categories:1"

        monkeypatch.setattr(settings, "QC_RULE_CATALOG_TTL", 0.0)
        response = await _post_qc(_body(_qc_batch_payload(job_3)))
        assert response.status_code == 200
        assert len(_catalog_requests(outbound)) == 2
        rows = await _fetch_qc_rows(job_3)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        snapshot = job.rule_set_snapshot
        assert snapshot["release_id"] == "categories:1"
        assert snapshot["rule_version_map"] == {
            "rule-fixed-demo": "V9.0",
            "rule-custom-demo": "V9.0",
            "rule-ai-demo": "V9.0",
        }
    finally:
        await _cleanup_qc_jobs([job_1, job_2, job_3])


async def test_qc04_force_refresh_entry_bypasses_shared_window(monkeypatch) -> None:
    """S2：共享窗口内重复取目录只发 1 次 GET；force_refresh=True 穿透强刷并更新共享快照。"""
    catalog_v1 = _rule_catalog()
    catalog_v2 = _rule_catalog(latest_version="V3.0", generated_at="2026-11-25T15:05:00")
    outbound = _stub_gsi_contract(monkeypatch, rule_catalog=[catalog_v1, catalog_v2])

    first = await rule_catalog_module.fetch_rule_catalog()
    second = await rule_catalog_module.fetch_rule_catalog()
    assert len(_catalog_requests(outbound)) == 1
    assert first["generated_at"] == "2026-11-25T15:00:00"
    assert second["generated_at"] == "2026-11-25T15:00:00"

    forced = await rule_catalog_module.fetch_rule_catalog(force_refresh=True)
    assert len(_catalog_requests(outbound)) == 2
    assert forced["generated_at"] == "2026-11-25T15:05:00"
    assert forced["teams"][0]["categories"][0]["releases"][0]["rules"][0]["version_no"] == "V3.0"

    reused = await rule_catalog_module.fetch_rule_catalog()
    assert len(_catalog_requests(outbound)) == 2
    assert reused["generated_at"] == "2026-11-25T15:05:00"

    monkeypatch.setattr(settings, "QC_RULE_CATALOG_TTL", 0.0)
    expired = await rule_catalog_module.fetch_rule_catalog()
    assert len(_catalog_requests(outbound)) == 3
    assert expired["generated_at"] == "2026-11-25T15:05:00"


@requires_db
async def test_qc04_catalog_repeated_failures_fail_job_without_fallback(monkeypatch) -> None:
    """S2：qc04 连续三次 5xx → 共 3 次 GET、只发 progress 与 failed 终态回调不判规则，任务 failed + RULE_CATALOG_UNAVAILABLE。"""
    responses = [
        httpx.Response(503, json={"code": 503, "msg": "服务不可用", "data": None})
        for _ in range(3)
    ]
    outbound = _stub_gsi_contract(monkeypatch, rule_responses=responses)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert job.status == "failed"
        assert job.error_code == "RULE_CATALOG_UNAVAILABLE"
        assert job.error_message == RULE_CATALOG_UNAVAILABLE_MESSAGE
        assert job.finished_time is not None
        assert job.rule_release_id is None
        assert job.rule_set_snapshot is None
        steps = rows["steps"]
        assert [step.step for step in steps] == ["fetch_recording", "asr", "get_rule_catalog"]
        assert [step.status for step in steps] == ["succeeded", "succeeded", "failed"]
        assert steps[2].error_code == "RULE_CATALOG_UNAVAILABLE"
        assert steps[2].error_message == RULE_CATALOG_UNAVAILABLE_MESSAGE
        assert rows["result"] is None
        assert rows["report"] is None
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("failed", "succeeded", 3),
        ]
        failed_payload = rows["ledgers"][-1].request_payload
        assert failed_payload["status"] == "failed"
        assert failed_payload["error_code"] == "RULE_CATALOG_UNAVAILABLE"
        assert failed_payload["error_message"] == RULE_CATALOG_UNAVAILABLE_MESSAGE
        assert len(_catalog_requests(outbound)) == 3
        assert [sent["body"]["status"] for sent in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "failed",
        ]
        assert events == []
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_catalog_non_retryable_response_fails_without_retry(monkeypatch) -> None:
    """S2：qc04 外层 401（不可重试）只拉一次即失败，任务 failed + RULE_CATALOG_UNAVAILABLE。"""
    outbound = _stub_gsi_contract(
        monkeypatch,
        rule_responses=[
            httpx.Response(200, json={"code": 401, "msg": "认证失败", "data": None})
        ],
    )
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert job.status == "failed"
        assert job.error_code == "RULE_CATALOG_UNAVAILABLE"
        assert job.error_message == RULE_CATALOG_UNAVAILABLE_MESSAGE
        assert job.rule_set_snapshot is None
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("failed", "succeeded", 3),
        ]
        failed_payload = rows["ledgers"][-1].request_payload
        assert failed_payload["status"] == "failed"
        assert failed_payload["error_code"] == "RULE_CATALOG_UNAVAILABLE"
        assert failed_payload["error_message"] == RULE_CATALOG_UNAVAILABLE_MESSAGE
        assert len(_catalog_requests(outbound)) == 1
        assert [sent["body"]["status"] for sent in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "failed",
        ]
        assert events == []
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_preset_release_wins_and_difference_is_logged(monkeypatch) -> None:
    """GSI 预选与目录重算（关单 2026-11-23 重算为 categories:101）不一致时用预选值，仅记 warning。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    messages: list[str] = []
    handler = logger.add(messages.append, level="WARNING")
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.rule_release_id == "categories:1"
        snapshot = job.rule_set_snapshot
        assert snapshot["release_id"] == "categories:1"
        assert snapshot["categories"][0]["release_id"] == "1"
        assert snapshot["rule_version_map"] == {
            "rule-fixed-demo": "V1.0",
            "rule-custom-demo": "V1.0",
            "rule-ai-demo": "V1.0",
        }
        report = rows["report"]
        assert report is not None
        assert report.payload["rule_release_id"] == "categories:1"
        warnings = "\n".join(messages)
        assert "categories:1" in warnings
        assert "categories:101" in warnings
        assert len(_catalog_requests(outbound)) == 1
    finally:
        logger.remove(handler)
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_selects_release_by_ticket_or_interaction_close_time(monkeypatch) -> None:
    """无预选时按关单时间重算：有子单用 tickets[].close_time，无子单用 interaction.close_time。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    ticket_job = f"qc-{uuid.uuid4().hex[:12]}"
    no_ticket_job = f"qc-{uuid.uuid4().hex[:12]}"
    ticket_payload = _qc_batch_payload(ticket_job)
    ticket_input = ticket_payload["jobs"][0]["input"]
    ticket_input["assignment_context"][0].pop("release_id")
    # 子单关单早于 101 生效点（2026-11-20）→ 只能选旧发布 categories:1；interaction.close_time 仍在 101 区间
    ticket_input["tickets"][0]["close_time"] = "2026-11-19T09:30:00"
    no_ticket_payload = _qc_batch_payload(no_ticket_job)
    _apply_no_ticket_shape(no_ticket_payload)
    no_ticket_input = no_ticket_payload["jobs"][0]["input"]
    no_ticket_input["assignment_context"][0].pop("release_id")
    no_ticket_input["interaction"]["close_time"] = "2026-11-19T09:30:00"
    try:
        for payload, job_id in ((ticket_payload, ticket_job), (no_ticket_payload, no_ticket_job)):
            response = await _post_qc(_body(payload))
            assert response.status_code == 200
            assert response.json()["data"] == {"accepted": 1, "rejected": []}
            rows = await _fetch_qc_rows(job_id)
            job = rows["job"]
            assert job is not None and job.status == "succeeded"
            assert job.rule_release_id == "categories:1"
            snapshot = job.rule_set_snapshot
            assert snapshot["release_id"] == "categories:1"
            assert snapshot["categories"][0]["release_id"] == "1"
            assert snapshot["rule_version_map"]["rule-fixed-demo"] == "V1.0"
            report = rows["report"]
            assert report is not None
            assert report.payload["rule_release_id"] == "categories:1"
        assert len(_catalog_requests(outbound)) == 2
        assert len(_callback_requests(outbound)) == 6
    finally:
        await _cleanup_qc_jobs([ticket_job, no_ticket_job])


@requires_db
async def test_qc04_reselects_each_ticket_by_its_own_close_time(monkeypatch) -> None:
    """Q-06：多子单按各自 close_time 逐单选版（is_primary 不参与），组合不一致仅记 warning。"""
    _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    task_input = payload["jobs"][0]["input"]
    task_input["assignment_context"][0].pop("release_id")
    primary = task_input["tickets"][0]
    primary.update({"is_primary": True, "close_time": "2026-11-19T09:30:00"})
    second = dict(primary)
    second.update(
        {
            "ticket_id": "INC-DEMO-002",
            "is_primary": False,
            "close_time": "2026-11-23T09:30:00",
        }
    )
    task_input["tickets"].append(second)
    messages: list[str] = []
    handler = logger.add(messages.append, level="WARNING")
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.rule_release_id == "categories:1"
        assert job.rule_set_snapshot["release_id"] == "categories:1"
        warnings = "\n".join(messages)
        assert "categories:1" in warnings
        assert "categories:101" in warnings
    finally:
        logger.remove(handler)
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_preset_release_is_preserved_raw_for_multiple_categories(monkeypatch) -> None:
    """多分类预选 categories:21-12 原样回传（不按分类顺序重建），分类按目录顺序冻结。"""
    catalog = {
        "schema_version": "4.0",
        "scoring_model": "category_rule",
        "score_owner": "ai",
        "time_basis": "ticket_close_time",
        "source": "category_releases",
        "generated_at": "2026-11-25T15:00:00",
        "thresholds": {"improve": 60, "pass": 70},
        "teams": [
            {
                "bus_team_id": 5,
                "team_name": "示例团队",
                "status": "1",
                "categories": [
                    {
                        "category_id": "cat-a",
                        "name": "服务规范",
                        "releases": [
                            {
                                "category_id": "cat-a",
                                "name": "服务规范",
                                "weight": 60,
                                "pass_score": 70,
                                "max_score": 100,
                                "release_id": "12",
                                "version_no": 1,
                                "effective_at": "2026-11-01T09:00:00",
                                "rules": [
                                    {
                                        "rule_id": "rule-a",
                                        "version_no": "V1.0",
                                        "name": "规则A",
                                        "kind": "ai",
                                        "category_id": "cat-a",
                                        "scenarios": ["Incident"],
                                        "max_score": 100,
                                        "config": {"kind": "ai"},
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "category_id": "cat-b",
                        "name": "通话礼仪",
                        "releases": [
                            {
                                "category_id": "cat-b",
                                "name": "通话礼仪",
                                "weight": 40,
                                "pass_score": 70,
                                "max_score": 100,
                                "release_id": "21",
                                "version_no": 2,
                                "effective_at": "2026-11-10T09:00:00",
                                "rules": [
                                    {
                                        "rule_id": "rule-b",
                                        "version_no": "V2.0",
                                        "name": "规则B",
                                        "kind": "fixed",
                                        "category_id": "cat-b",
                                        "scenarios": ["Incident"],
                                        "max_score": 100,
                                        "config": {"kind": "fixed"},
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        ],
    }
    _stub_gsi_contract(monkeypatch, rule_catalog=catalog)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    payload["jobs"][0]["input"]["assignment_context"][0]["release_id"] = "categories:21-12"
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.rule_release_id == "categories:21-12"
        snapshot = job.rule_set_snapshot
        assert snapshot["release_id"] == "categories:21-12"
        assert [category["category_id"] for category in snapshot["categories"]] == [
            "cat-a",
            "cat-b",
        ]
        assert [category["release_id"] for category in snapshot["categories"]] == ["12", "21"]
        assert [rule["rule_id"] for rule in snapshot["rules"]] == ["rule-a", "rule-b"]
        assert snapshot["rule_version_map"] == {"rule-a": "V1.0", "rule-b": "V2.0"}
        report = rows["report"]
        assert report is not None
        assert report.payload["rule_release_id"] == "categories:21-12"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_preset_missing_in_catalog_fails_with_release_not_found(monkeypatch) -> None:
    """S2：预选 release_id 不在目录中 → 选版步失败 RULE_RELEASE_NOT_FOUND，不冻结快照、只发 failed 终态回调。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    payload["jobs"][0]["input"]["assignment_context"][0]["release_id"] = "categories:999"
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert job.status == "failed"
        assert job.error_code == "RULE_RELEASE_NOT_FOUND"
        assert job.error_message == "预选规则版本不存在"
        assert job.rule_release_id is None
        assert job.rule_set_snapshot is None
        steps = rows["steps"]
        assert [step.step for step in steps] == [
            "fetch_recording",
            "asr",
            "get_rule_catalog",
            "select_release",
        ]
        assert [step.status for step in steps] == ["succeeded", "succeeded", "succeeded", "failed"]
        assert steps[3].error_code == "RULE_RELEASE_NOT_FOUND"
        assert steps[3].error_message == "预选规则版本不存在"
        assert rows["result"] is None
        assert rows["report"] is None
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("failed", "succeeded", 3),
        ]
        failed_payload = rows["ledgers"][-1].request_payload
        assert failed_payload["status"] == "failed"
        assert failed_payload["error_code"] == "RULE_RELEASE_NOT_FOUND"
        assert failed_payload["error_message"] == "预选规则版本不存在"
        assert len(_catalog_requests(outbound)) == 1
        assert [sent["body"]["status"] for sent in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "failed",
        ]
        assert events == []
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_frozen_snapshot_is_reused_without_catalog_call(monkeypatch) -> None:
    """已冻结 rule_set_snapshot 的任务续跑：只读快照不外呼 qc04，规则集不被重写。"""
    from app.core.database import async_session_factory
    from app.modules.voice.qc_job.crud import VoiceQcJobCRUD
    from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema
    from app.modules.voice.qc_job.service import VoiceQcJobService

    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    job_input = payload["jobs"][0]["input"]
    frozen_rule = {
        "rule_id": "rule-frozen",
        "version_no": "V1.0",
        "name": "冻结规则",
        "kind": "ai",
        "category_id": "cat-frozen",
        "scenarios": ["Incident"],
        "max_score": 100,
        "config": {"kind": "ai"},
    }
    frozen_snapshot = {
        "schema_version": "4.0",
        "scoring_model": "category_rule",
        "score_owner": "ai",
        "team_id": 5,
        "team_name": "示例团队",
        "release_id": "categories:1",
        "source": "category_releases",
        "time_basis": "ticket_close_time",
        "categories": [
            {
                "category_id": "cat-frozen",
                "name": "冻结分类",
                "weight": 100,
                "pass_score": 70,
                "max_score": 100,
                "release_id": "1",
                "version_no": 1,
                "rules": [frozen_rule],
            }
        ],
        "rules": [frozen_rule],
        "rule_version_map": {"rule-frozen": "V1.0"},
        "thresholds": {"improve": 60, "pass": 70},
    }
    try:
        async with async_session_factory() as session, session.begin():
            await VoiceQcJobCRUD(session).create(
                data=VoiceQcJobCreateSchema(
                    job_id=job_id,
                    batch_id=job_input["batch_id"],
                    result_id=job_input["result_id"],
                    interaction_id=job_input["interaction_id"],
                    call_id=job_input["call_id"],
                    bus_team_id=job_input["bus_team_id"],
                    callback_url=job_input["callback_url"],
                    tickets=job_input["tickets"],
                    interaction=job_input["interaction"],
                    assignment_context=job_input["assignment_context"],
                    recording=job_input["recording"],
                    options=job_input["options"],
                    scoring_policy=job_input["scoring_policy"],
                )
            )
        assert await VoiceQcJobService().update_fields(
            job_id,
            attempt=1,
            rule_release_id="categories:1",
            rule_set_snapshot=frozen_snapshot,
        )
        await runner_module.run_qc_job(job_id)

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.rule_set_snapshot == frozen_snapshot
        steps = rows["steps"]
        assert steps[2].output == {"rule_count": 1, "source": "frozen_snapshot"}
        assert steps[3].output == {
            "category_count": 1,
            "release_id": "categories:1",
            "rule_count": 1,
            "source": "frozen_snapshot",
        }
        result = rows["result"]
        assert result is not None
        assert [item["rule_id"] for item in result.rule_results] == ["rule-frozen"]
        assert result.category_results[0]["category_id"] == "cat-frozen"
        report = rows["report"]
        assert report is not None
        assert report.payload["rule_release_id"] == "categories:1"
        assert _catalog_requests(outbound) == []
        assert len(_callback_requests(outbound)) == 3
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]
        assert events == [
            {"scene": "qc-rule-judge"},
            {"render": {"language": "zh-CN"}},
            {"scene": "qc-report-summary"},
            {"render": {"language": "zh-CN"}},
        ]
    finally:
        await _cleanup_qc_jobs([job_id])


def _judge_rule(
    rule_id: str,
    *,
    kind: str = "ai",
    max_score: float = 100,
    category_id: str = "cat-demo",
    scenarios: list[str] | None = None,
    config: dict[str, Any] | None = None,
    version_no: str = "V1.0",
) -> dict[str, Any]:
    """构造单条冻结规则（可选 scenarios 与 kind 专属 config 字段）。"""
    config_payload: dict[str, Any] = {"kind": kind}
    if config:
        config_payload.update(config)
    rule: dict[str, Any] = {
        "rule_id": rule_id,
        "version_no": version_no,
        "name": rule_id,
        "kind": kind,
        "category_id": category_id,
        "max_score": max_score,
        "config": config_payload,
    }
    if scenarios is not None:
        rule["scenarios"] = scenarios
    return rule


def _category_spec(
    category_id: str,
    *,
    rules: list[dict[str, Any]],
    name: str = "服务规范",
    weight: int = 100,
    pass_score: int = 70,
    release_id: str = "1",
) -> dict[str, Any]:
    """构造目录里的单个分类（含一条发布版本）。"""
    return {
        "category_id": category_id,
        "name": name,
        "releases": [
            {
                "category_id": category_id,
                "name": name,
                "weight": weight,
                "pass_score": pass_score,
                "max_score": 100,
                "release_id": release_id,
                "version_no": 1,
                "effective_at": "2026-11-01T09:00:00",
                "rules": rules,
            }
        ],
    }


def _catalog_with(*categories: dict[str, Any]) -> dict[str, Any]:
    """构造单团队目录（分类按传入顺序）。"""
    return {
        "schema_version": "4.0",
        "scoring_model": "category_rule",
        "score_owner": "ai",
        "time_basis": "ticket_close_time",
        "source": "category_releases",
        "generated_at": "2026-11-25T15:00:00",
        "thresholds": {"improve": 60, "pass": 70},
        "teams": [
            {
                "bus_team_id": 5,
                "team_name": "示例团队",
                "status": "1",
                "categories": list(categories),
            }
        ],
    }


@requires_db
async def test_qc05_all_not_applicable_job_is_not_scored_with_null_scores(monkeypatch) -> None:
    """S1+S2+S3：无子单（Phone）与 Incident 规则无交集 → 全不适用，三处分数 null 且无模型调用。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    payload = _qc_batch_payload(job_id)
    _apply_no_ticket_shape(payload)
    try:
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        result = rows["result"]
        assert result is not None
        expected_rules = [
            {
                "rule_id": rule_id,
                "version_no": "V1.0",
                "category_id": "cat-demo",
                "raw_score": None,
                "awarded_score": None,
                "deduction": None,
                "passed": None,
                "reason": "本次业务场景不涉及此规则",
                "evidence": [],
                "status": "not_applicable",
            }
            for rule_id in ("rule-fixed-demo", "rule-custom-demo", "rule-ai-demo")
        ]
        assert result.rule_results == expected_rules
        assert result.category_results == [
            {
                "category_id": "cat-demo",
                "score": None,
                "passed": None,
                "reason": "本分类所有规则不适用",
                "status": "not_applicable",
            }
        ]
        assert result.status == "not_scored"
        assert result.scoring_status == "not_scored"
        assert result.total_score is None
        assert result.final_grade == "无有效评分"
        assert result.summary["total_score"] is None
        assert result.summary["final_grade"] == "无有效评分"

        report = rows["report"]
        assert report is not None
        report_payload = report.payload
        assert "work_order_ticket" not in report_payload["summary"]
        assert report_payload["summary"]["total_score"] is None
        assert report_payload["summary"]["final_grade"] == "无有效评分"
        assert report_payload["scoring"]["status"] == "not_scored"
        assert report_payload["scoring"]["total_score"] is None
        assert report_payload["scoring"]["ai_score"] is None
        assert report_payload["scoring"]["final_grade"] == "无有效评分"
        assert report_payload["scoring"]["dimension_scores"] == {}
        assert report_payload["rule_results"] == expected_rules
        assert report_payload["category_results"] == result.category_results

        ledgers = rows["ledgers"]
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]
        assert ledgers[-1].request_payload["result"]["scoring"]["status"] == "not_scored"
        assert len(_callback_requests(outbound)) == 3
        assert len(events.llm_calls) == 0
        assert len(events.summary_calls) == 1
        assert events == [
            {"scene": "qc-rule-judge"},
            {"render": {"language": "zh-CN"}},
            {"scene": "qc-report-summary"},
            {"render": {"language": "zh-CN"}},
        ]
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc05_rule_tristate_branches_and_exclude_policy_category_score(monkeypatch) -> None:
    """S2+S3：fixed 通过/失败/缺字段、custom 带证据、ai 不适用各走三态；剔除口径分类分只算可判定规则。"""
    catalog = _catalog_with(
        _category_spec(
            "cat-demo",
            rules=[
                _judge_rule(
                    "rule-fixed-pass",
                    kind="fixed",
                    max_score=20,
                    scenarios=["Incident"],
                    config={
                        "groups": [
                            {
                                "logic": "AND",
                                "rows": [
                                    {
                                        "field": "contact_type",
                                        "judge": "eq",
                                        "value": "Phone",
                                        "logic": "AND",
                                    },
                                    {
                                        "field": "short_description",
                                        "judge": "contains",
                                        "value": "VPN",
                                        "logic": "AND",
                                    },
                                ],
                            }
                        ]
                    },
                ),
                _judge_rule(
                    "rule-fixed-case",
                    kind="fixed",
                    max_score=20,
                    scenarios=["Incident"],
                    config={
                        "groups": [
                            {
                                "logic": "AND",
                                "rows": [
                                    {
                                        "field": "short_description",
                                        "judge": "contains",
                                        "value": "vpn",
                                        "logic": "AND",
                                    }
                                ],
                            }
                        ]
                    },
                ),
                _judge_rule(
                    "rule-fixed-missing",
                    kind="fixed",
                    max_score=20,
                    scenarios=["Incident"],
                    config={
                        "groups": [
                            {
                                "logic": "AND",
                                "rows": [
                                    {
                                        "field": "detail.nonexistent",
                                        "judge": "eq",
                                        "value": "x",
                                        "logic": "AND",
                                    }
                                ],
                            }
                        ]
                    },
                ),
                _judge_rule(
                    "rule-custom-partial",
                    kind="custom",
                    max_score=20,
                    scenarios=["Incident"],
                    config={
                        "path": {
                            "channel": "Phone",
                            "target": "工单",
                            "field": ["short_description"],
                        },
                        "content": "检查标题是否包含问题对象。",
                    },
                ),
                _judge_rule(
                    "rule-ai-na",
                    kind="ai",
                    max_score=20,
                    scenarios=["Request"],
                    config={"dataScope": ["工单全部字段"], "prompt": "不适用分支"},
                ),
            ],
        )
    )
    outbound = _stub_gsi_contract(monkeypatch, rule_catalog=catalog)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {
                "status": "scored",
                "raw_score": 80,
                "reason": "部分完成",
                "evidence": [
                    {
                        "source_type": "ticket_field",
                        "text": "工单标题为 VPN连接异常",
                        "field_name": "short_description",
                        "field_value": "VPN连接异常",
                        "extra": "drop-me",
                    }
                ],
            }
        ],
    )
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        result = rows["result"]
        assert result is not None
        assert [item["rule_id"] for item in result.rule_results] == [
            "rule-fixed-pass",
            "rule-fixed-case",
            "rule-fixed-missing",
            "rule-custom-partial",
            "rule-ai-na",
        ]
        by_rule = {item["rule_id"]: item for item in result.rule_results}
        assert by_rule["rule-fixed-pass"] == {
            "rule_id": "rule-fixed-pass",
            "version_no": "V1.0",
            "category_id": "cat-demo",
            "raw_score": 100.0,
            "awarded_score": 20.0,
            "deduction": 0.0,
            "passed": True,
            "reason": "固定规则校验通过",
            "evidence": [],
            "status": "scored",
        }
        assert by_rule["rule-fixed-case"] == {
            "rule_id": "rule-fixed-case",
            "version_no": "V1.0",
            "category_id": "cat-demo",
            "raw_score": 0.0,
            "awarded_score": 0.0,
            "deduction": 20.0,
            "passed": False,
            "reason": "固定规则未通过校验",
            "evidence": [],
            "status": "scored",
        }
        assert by_rule["rule-fixed-missing"] == {
            "rule_id": "rule-fixed-missing",
            "version_no": "V1.0",
            "category_id": "cat-demo",
            "raw_score": 0.0,
            "awarded_score": 0.0,
            "deduction": 20.0,
            "passed": False,
            "reason": "缺少判定字段：detail.nonexistent",
            "evidence": [],
            "status": "missing",
        }
        assert by_rule["rule-custom-partial"] == {
            "rule_id": "rule-custom-partial",
            "version_no": "V1.0",
            "category_id": "cat-demo",
            "raw_score": 80.0,
            "awarded_score": 16.0,
            "deduction": 4.0,
            "passed": True,
            "reason": "部分完成",
            "evidence": [
                {
                    "source_type": "ticket_field",
                    "text": "工单标题为 VPN连接异常",
                    "field_name": "short_description",
                    "field_value": "VPN连接异常",
                }
            ],
            "status": "scored",
        }
        assert by_rule["rule-ai-na"] == {
            "rule_id": "rule-ai-na",
            "version_no": "V1.0",
            "category_id": "cat-demo",
            "raw_score": None,
            "awarded_score": None,
            "deduction": None,
            "passed": None,
            "reason": "本次业务场景不涉及此规则",
            "evidence": [],
            "status": "not_applicable",
        }
        assert result.category_results == [
            {
                "category_id": "cat-demo",
                "score": 45.0,
                "passed": False,
                "reason": "部分规则未通过",
                "status": "scored",
            }
        ]
        assert float(result.total_score) == 45.0
        assert result.final_grade == "较差"
        assert result.status == "scored"
        report = rows["report"]
        assert report is not None
        scoring = report.payload["scoring"]
        assert scoring["total_score"] == 45.0
        assert scoring["ai_score"] == 45.0
        assert scoring["final_grade"] == "较差"
        assert scoring["dimension_scores"] == {"服务规范": 45.0}
        assert scoring["status"] == "scored"
        assert len(events.llm_calls) == 1
        human_payload = json.loads(events.llm_calls[0]["messages"][1].content)
        assert human_payload["rule"]["rule_id"] == "rule-custom-partial"
        assert human_payload["materials"] == {"fields": {"short_description": "VPN连接异常"}}
        assert len(_callback_requests(outbound)) == 3
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc05_partial_not_applicable_golden_shapes_and_evidence_normalization(monkeypatch) -> None:
    """S2+S3：部分不适用黄金形状（raw80/max60→awarded48）+ 证据只留 ticket_field 4 键与 audio 7 键。"""
    catalog = _catalog_with(
        _category_spec(
            "cat-demo",
            rules=[
                _judge_rule(
                    "rule-confirm",
                    kind="custom",
                    max_score=60,
                    scenarios=["Incident"],
                    config={
                        "path": {
                            "channel": "Phone",
                            "target": "工单",
                            "field": ["short_description"],
                        },
                        "content": "确认问题是否已解决。",
                    },
                ),
                _judge_rule(
                    "rule-close",
                    kind="ai",
                    max_score=40,
                    scenarios=["Request"],
                    config={"dataScope": ["通话转录"], "prompt": "核对结单回复。"},
                ),
            ],
        )
    )
    _stub_gsi_contract(monkeypatch, rule_catalog=catalog)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {
                "status": "scored",
                "raw_score": 80,
                "reason": "部分完成，按该规则扣分标准扣除未完成部分",
                "evidence": [
                    {
                        "source_type": "ticket_field",
                        "text": "工单标题为 VPN连接异常",
                        "field_name": "short_description",
                        "field_value": "VPN连接异常",
                        "ignored": 1,
                    },
                    {"source_type": "knowledge", "text": "知识库片段", "doc_id": "KB-1"},
                    {
                        "source_type": "audio",
                        "text": "座席确认问题已恢复",
                        "time_label": "00:10",
                        "started_at_seconds": 10,
                        "ended_at_seconds": 18,
                        "transcript_text": "座席：问题已恢复。",
                    },
                ],
            }
        ],
    )
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        result = rows["result"]
        assert result is not None
        assert result.rule_results == [
            {
                "rule_id": "rule-confirm",
                "version_no": "V1.0",
                "category_id": "cat-demo",
                "raw_score": 80.0,
                "awarded_score": 48.0,
                "deduction": 12.0,
                "passed": True,
                "reason": "部分完成，按该规则扣分标准扣除未完成部分",
                "evidence": [
                    {
                        "source_type": "ticket_field",
                        "text": "工单标题为 VPN连接异常",
                        "field_name": "short_description",
                        "field_value": "VPN连接异常",
                    },
                    {
                        "source_type": "audio",
                        "text": "座席确认问题已恢复",
                        "time_label": "00:10",
                        "started_at_seconds": 10,
                        "ended_at_seconds": 18,
                        "audio_url": "https://storage.example.com/recording.mp3",
                        "transcript_text": "座席：问题已恢复。",
                    },
                ],
                "status": "scored",
            },
            {
                "rule_id": "rule-close",
                "version_no": "V1.0",
                "category_id": "cat-demo",
                "raw_score": None,
                "awarded_score": None,
                "deduction": None,
                "passed": None,
                "reason": "本次业务场景不涉及此规则",
                "evidence": [],
                "status": "not_applicable",
            },
        ]
        assert result.category_results == [
            {
                "category_id": "cat-demo",
                "score": 80.0,
                "passed": True,
                "reason": "规则整体执行较好，部分内容待完善",
                "status": "scored",
            }
        ]
        assert result.status == "scored"
        assert result.scoring_status == "scored"
        assert float(result.total_score) == 80.0
        assert result.final_grade == "一般"
        assert result.summary["total_score"] == 80.0
        assert result.summary["final_grade"] == "一般"
        report = rows["report"]
        assert report is not None
        scoring = report.payload["scoring"]
        assert scoring["total_score"] == 80.0
        assert scoring["ai_score"] == 80.0
        assert scoring["final_grade"] == "一般"
        assert scoring["dimension_scores"] == {"服务规范": 80.0}
        assert scoring["status"] == "scored"
        assert len(events.llm_calls) == 1
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc05_scoring_policy_exclude_vs_default_weights_multi_category(monkeypatch) -> None:
    """S2+S3：剔除口径归一并剔全不适用分类权重；缺省旧口径分母含 NA 且不归一化。"""
    catalog = _catalog_with(
        _category_spec(
            "cat-a",
            name="服务规范",
            weight=50,
            release_id="11",
            rules=[
                _judge_rule(
                    "rule-a",
                    kind="ai",
                    max_score=100,
                    scenarios=["Incident"],
                    config={"dataScope": ["工单全部字段"], "prompt": "检查服务规范。"},
                )
            ],
        ),
        _category_spec(
            "cat-b",
            name="通话礼仪",
            weight=30,
            release_id="12",
            rules=[
                _judge_rule(
                    "rule-b",
                    kind="ai",
                    max_score=100,
                    scenarios=["Request"],
                    config={"dataScope": ["通话转录"], "prompt": "检查通话礼仪。"},
                )
            ],
        ),
        _category_spec(
            "cat-c",
            name="问题解决",
            weight=20,
            release_id="13",
            rules=[
                _judge_rule(
                    "rule-c1",
                    kind="fixed",
                    max_score=50,
                    scenarios=["Incident"],
                    config={
                        "groups": [
                            {
                                "logic": "AND",
                                "rows": [
                                    {
                                        "field": "contact_type",
                                        "judge": "eq",
                                        "value": "Phone",
                                        "logic": "AND",
                                    }
                                ],
                            }
                        ]
                    },
                ),
                _judge_rule("rule-c2", kind="fixed", max_score=50, scenarios=["Request"]),
            ],
        ),
    )
    outbound = _stub_gsi_contract(monkeypatch, rule_catalog=catalog)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {"status": "scored", "raw_score": 80, "reason": "良好", "evidence": []},
            {"status": "scored", "raw_score": 80, "reason": "良好", "evidence": []},
        ],
    )
    exclude_job = f"qc-{uuid.uuid4().hex[:12]}"
    legacy_job = f"qc-{uuid.uuid4().hex[:12]}"
    exclude_payload = _qc_batch_payload(exclude_job)
    exclude_payload["jobs"][0]["input"]["assignment_context"][0]["release_id"] = (
        "categories:11-12-13"
    )
    legacy_payload = _qc_batch_payload(legacy_job)
    legacy_payload["jobs"][0]["input"]["assignment_context"][0]["release_id"] = (
        "categories:11-12-13"
    )
    legacy_payload["jobs"][0]["input"].pop("scoring_policy")
    try:
        response = await _post_qc(_body(exclude_payload))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(exclude_job)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.scoring_policy == "exclude_not_applicable_v1"
        result = rows["result"]
        assert result is not None
        assert result.category_results == [
            {
                "category_id": "cat-a",
                "score": 80.0,
                "passed": True,
                "reason": "规则整体执行较好",
                "status": "scored",
            },
            {
                "category_id": "cat-b",
                "score": None,
                "passed": None,
                "reason": "本分类所有规则不适用",
                "status": "not_applicable",
            },
            {
                "category_id": "cat-c",
                "score": 100.0,
                "passed": True,
                "reason": "规则整体执行较好，部分内容待完善",
                "status": "scored",
            },
        ]
        assert float(result.total_score) == 85.71
        assert result.final_grade == "一般"
        exclude_report = rows["report"]
        assert exclude_report is not None
        exclude_scoring = exclude_report.payload["scoring"]
        assert exclude_scoring["total_score"] == 85.71
        assert exclude_scoring["final_grade"] == "一般"
        assert exclude_scoring["dimension_scores"] == {"服务规范": 80.0, "问题解决": 100.0}
        assert exclude_scoring["status"] == "scored"

        response = await _post_qc(_body(legacy_payload))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(legacy_job)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.scoring_policy is None
        result = rows["result"]
        assert result is not None
        assert result.category_results == [
            {
                "category_id": "cat-a",
                "score": 80.0,
                "passed": True,
                "reason": "规则整体执行较好",
                "status": "scored",
            },
            {
                "category_id": "cat-b",
                "score": None,
                "passed": None,
                "reason": "本分类所有规则不适用",
                "status": "not_applicable",
            },
            {
                "category_id": "cat-c",
                "score": 50.0,
                "passed": False,
                "reason": "规则整体执行较好，部分内容待完善",
                "status": "scored",
            },
        ]
        assert float(result.total_score) == 50.0
        assert result.final_grade == "较差"
        legacy_report = rows["report"]
        assert legacy_report is not None
        legacy_scoring = legacy_report.payload["scoring"]
        assert legacy_scoring["total_score"] == 50.0
        assert legacy_scoring["final_grade"] == "较差"
        assert legacy_scoring["dimension_scores"] == {"服务规范": 80.0, "问题解决": 50.0}
        assert legacy_scoring["status"] == "scored"
        assert len(events.llm_calls) == 2
        assert len(_callback_requests(outbound)) == 6
        assert len(rows["ledgers"]) == 3
    finally:
        await _cleanup_qc_jobs([exclude_job, legacy_job])


@requires_db
async def test_qc05_llm_technical_failure_fails_job_without_masking_as_missing(monkeypatch) -> None:
    """S3：模型上游异常或 scored 缺有效数值都让任务 failed + LLM_FAILED，不包装成规则级 missing。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            RuntimeError("upstream boom"),
            {"status": "scored", "raw_score": None, "reason": "缺分值", "evidence": []},
        ],
    )
    first_job = f"qc-{uuid.uuid4().hex[:12]}"
    second_job = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        for job_id in (first_job, second_job):
            response = await _post_qc(_body(_qc_batch_payload(job_id)))
            assert response.status_code == 200
            assert response.json()["data"] == {"accepted": 1, "rejected": []}
            rows = await _fetch_qc_rows(job_id)
            job = rows["job"]
            assert job is not None
            assert job.status == "failed"
            assert job.error_code == "LLM_FAILED"
            assert job.error_message == "规则执行失败：模型服务不可用"
            assert job.finished_time is not None
            steps = rows["steps"]
            assert [step.step for step in steps] == [
                "fetch_recording",
                "asr",
                "get_rule_catalog",
                "select_release",
                "judge_rules",
            ]
            assert [step.status for step in steps] == [
                "succeeded",
                "succeeded",
                "succeeded",
                "succeeded",
                "failed",
            ]
            assert steps[4].error_code == "LLM_FAILED"
            assert steps[4].error_message == "规则执行失败：模型服务不可用"
            assert rows["result"] is None
            assert rows["report"] is None
            assert _ledger_kinds(rows) == [
                ("accepted", "succeeded", 1),
                ("running", "succeeded", 2),
                ("failed", "succeeded", 3),
            ]
            failed_payload = rows["ledgers"][-1].request_payload
            assert failed_payload["status"] == "failed"
            assert failed_payload["error_code"] == "LLM_FAILED"
            assert failed_payload["error_message"] == "规则执行失败：模型服务不可用"
        assert len(events.llm_calls) == 2
        assert [sent["body"]["status"] for sent in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "failed",
            "accepted",
            "running",
            "failed",
        ]
    finally:
        await _cleanup_qc_jobs([first_job, second_job])


@requires_db
async def test_qc05_missing_scene_row_fails_with_503_semantics_without_fallback(monkeypatch) -> None:
    """S3：场景配置行缺失 → 抛 503 SceneUnavailableError，任务 failed 且不回落占位结果。"""
    from app.core.agents.scenes import unavailable_error

    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    raised: list[Any] = []

    class _MissingRuntime:
        """运行时替身：模拟存量库缺 agent_config 行。"""

        async def scene(self, scene_key: str) -> SceneAssets:
            """按真实缺行口径抛 503 场景不可用。"""
            error = unavailable_error(scene_key)
            raised.append(error)
            raise error

    monkeypatch.setattr(runner_module, "get_agent_runtime", lambda: _MissingRuntime())
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert raised and raised[0].status_code == 503
        assert job.status == "failed"
        assert job.error_code == "LLM_FAILED"
        assert job.error_message == "规则执行失败：模型服务不可用"
        assert "场景 qc-rule-judge 未登记" not in job.error_message
        assert "sbp_ai_system_agent_config" not in job.error_message
        steps = rows["steps"]
        assert [step.step for step in steps][-1] == "judge_rules"
        assert steps[-1].status == "failed"
        assert steps[-1].error_code == "LLM_FAILED"
        assert rows["result"] is None
        assert rows["report"] is None
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("failed", "succeeded", 3),
        ]
        failed_payload = rows["ledgers"][-1].request_payload
        assert failed_payload["status"] == "failed"
        assert failed_payload["error_code"] == "LLM_FAILED"
        assert failed_payload["error_message"] == job.error_message
        assert [sent["body"]["status"] for sent in _callback_requests(outbound)] == [
            "accepted",
            "running",
            "failed",
        ]
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc06_terminal_callback_retries_with_backoff_new_signature_and_stable_body(
    monkeypatch,
) -> None:
    """S2：终态回调按 10/60/300s 退避重试，每次新时间戳新 nonce，正文原始字节一致。"""
    base_ms = now_ms()
    clock = {"value": base_ms}

    def _tick() -> int:
        """假时钟：每次取时间前进 1 秒，保证各次时间戳互异且仍在入站验签窗口内。"""
        clock["value"] += 1000
        return clock["value"]

    monkeypatch.setattr("app.core.security_signature.now_ms", _tick)
    outbound = _stub_gsi_contract(
        monkeypatch,
        callback_responses=[
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(503, json={"code": 503, "msg": "unavailable", "data": None}),
            httpx.ConnectTimeout("slow"),
            httpx.Response(429, json={"code": 429, "msg": "rate", "data": None}),
            httpx.Response(200, json={"code": 200, "message": "success"}),
        ],
    )
    waits = _capture_backoff_waits(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        assert waits == [10, 60, 300]

        terminal = _callback_requests(outbound, status="succeeded")
        assert len(terminal) == 4
        timestamps = [sent["headers"][HEADER_TIMESTAMP.lower()] for sent in terminal]
        nonces = [sent["headers"][HEADER_NONCE.lower()] for sent in terminal]
        signatures = [sent["headers"][HEADER_SIGNATURE.lower()] for sent in terminal]
        assert len(set(timestamps)) == 4
        assert len(set(nonces)) == 4
        assert len(set(signatures)) == 4
        assert len({sent["raw"] for sent in terminal}) == 1
        assert all(sent["body"] == terminal[0]["body"] for sent in terminal)

        rows = await _fetch_qc_rows(job_id)
        assert rows["job"].status == "succeeded"
        assert [
            (row.callback_kind, row.status, row.response_code, row.attempt)
            for row in rows["ledgers"]
        ] == [
            ("accepted", "succeeded", 200, 1),
            ("running", "succeeded", 200, 2),
            ("succeeded", "failed", 503, 3),
            ("succeeded", "failed", None, 4),
            ("succeeded", "failed", 429, 5),
            ("succeeded", "succeeded", 200, 6),
        ]
        timeout_ledger = rows["ledgers"][3]
        assert timeout_ledger.response_text is None
        assert timeout_ledger.error_message.startswith("GSI 契约调用超时")
        assert rows["steps"][7].output == {
            "callback_status": "succeeded",
            "response_code": 200,
        }
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc06_terminal_callback_4xx_is_not_retried(monkeypatch) -> None:
    """S2：终态回调 4xx 不可重试（retryable=False）→ 立即停止，记 failed 台账。"""
    outbound = _stub_gsi_contract(
        monkeypatch,
        callback_responses=[
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(400, json={"code": 400, "msg": "bad request", "data": None}),
        ],
    )
    waits = _capture_backoff_waits(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        assert waits == []
        assert len(_callback_requests(outbound, status="succeeded")) == 1

        rows = await _fetch_qc_rows(job_id)
        assert rows["job"].status == "succeeded"
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "failed", 3),
        ]
        assert rows["ledgers"][-1].response_code == 400
        assert rows["steps"][7].output == {
            "callback_status": "failed",
            "response_code": 400,
        }
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc06_terminal_callback_exhausted_marks_final_ledger_and_stops(monkeypatch) -> None:
    """S2：可重试失败用尽 4 次后终行记 exhausted，任务仍 succeeded，qc02 可补偿取回结果。"""
    outbound = _stub_gsi_contract(
        monkeypatch,
        callback_responses=[
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(200, json={"code": 200, "message": "success"}),
            *[
                httpx.Response(503, json={"code": 503, "msg": "unavailable", "data": None})
                for _ in range(4)
            ],
        ],
    )
    waits = _capture_backoff_waits(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}
        assert waits == [10, 60, 300]
        terminal = _callback_requests(outbound, status="succeeded")
        assert len(terminal) == 4

        rows = await _fetch_qc_rows(job_id)
        assert rows["job"].status == "succeeded"
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "failed", 3),
            ("succeeded", "failed", 4),
            ("succeeded", "failed", 5),
            ("succeeded", "exhausted", 6),
        ]
        assert [row.response_code for row in rows["ledgers"][2:]] == [503, 503, 503, 503]
        assert rows["steps"][7].output == {
            "callback_status": "exhausted",
            "response_code": 503,
        }

        path = f"/v1/qc/jobs/{job_id}"
        status_response = await call("GET", path, headers=_signed_headers("GET", path))
        assert status_response.status_code == 200
        assert "x-idempotent-replay" not in status_response.headers
        body = status_response.json()
        assert body["code"] == 200
        assert body["message"] == "success"
        data = body["data"]
        assert data["job_id"] == job_id
        assert data["status"] == "succeeded"
        assert data["progress"] == 100
        assert data["result"] == terminal[-1]["body"]["result"]
        assert data["result"] == rows["report"].payload
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc06_golden_no_ticket_callback_shape_and_time_format(monkeypatch) -> None:
    """S1+S2+S3 黄金样例（无子单）：回调顶层/result 键集对齐，时间墙钟字符串无时区后缀。"""
    golden_dir = (
        Path(__file__).resolve().parents[4]
        / "00-document"
        / "11-服务大脑-语音质检相关资料"
        / "01-语音质检需求接口文档 v3（GSI 提供）"
    )
    task_input = json.loads(
        (golden_dir / "质检任务输入示例_无子单.json").read_text(encoding="utf-8")
    )
    golden_callback = json.loads(
        (golden_dir / "质检结果完整回调示例_无子单.json").read_text(encoding="utf-8")
    )
    payload = {
        "batch_id": task_input["batch_id"],
        "callback_url": task_input["callback_url"],
        "jobs": [
            {
                "job_id": task_input["job_id"],
                "result_id": task_input["result_id"],
                "interaction_id": task_input["interaction_id"],
                "call_id": task_input["call_id"],
                "input": task_input,
            }
        ],
    }
    catalog = _catalog_with(
        _category_spec(
            "cat-demo",
            rules=[
                _judge_rule(
                    "rule-confirm",
                    kind="custom",
                    max_score=60,
                    scenarios=["Phone"],
                    config={
                        "path": {
                            "channel": "Phone",
                            "target": "工单",
                            "field": ["interaction.short_description"],
                        },
                        "content": "检查座席是否确认用户问题已解决。",
                    },
                ),
                _judge_rule(
                    "rule-close",
                    kind="ai",
                    max_score=40,
                    scenarios=["Phone"],
                    config={
                        "dataScope": ["工单全部字段", "通话转录"],
                        "prompt": "检查座席是否在结束前确认用户可正常使用。",
                    },
                ),
            ],
        )
    )
    judgement = {
        "status": "scored",
        "raw_score": 80,
        "reason": "部分完成，按该规则扣分标准扣除未完成部分",
        "evidence": [
            {
                "source_type": "ticket_field",
                "text": "邮箱无法登录",
                "field_name": "interaction.short_description",
                "field_value": "邮箱无法登录",
            }
        ],
    }
    outbound = _stub_gsi_contract(monkeypatch, rule_catalog=catalog)
    _stub_qc_scene(
        monkeypatch,
        judgements=[copy.deepcopy(judgement), copy.deepcopy(judgement)],
    )
    job_id = task_input["job_id"]
    try:
        await _cleanup_qc_jobs([job_id])
        response = await _post_qc(_body(payload))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None
        assert job.status == "succeeded"
        assert job.recording["begin_at"] == "2026-11-23 09:20:00"
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]

        terminal = _callback_requests(outbound, status="succeeded")
        assert len(terminal) == 1
        sent = terminal[0]
        body = sent["body"]
        golden_result = golden_callback["result"]
        assert set(body) == set(golden_callback)
        for field in ("job_id", "result_id", "batch_id", "interaction_id"):
            assert body[field] == golden_callback[field]
        assert body["status"] == "succeeded"
        assert body["progress"] == 100
        assert rows["ledgers"][-1].request_payload == body

        raw_bytes = sent["raw"]
        assert b'"2026-11-23T09:00:00"' in raw_bytes
        assert b'"2026-11-23T09:40:00"' in raw_bytes
        assert b"+08:00" not in raw_bytes

        result = body["result"]
        assert set(result) == set(golden_result)
        assert result == rows["report"].payload
        assert result["schema_version"] == "4.0"
        assert result["result_id"] == "result-demo-no-ticket"
        assert result["job_id"] == job_id
        assert result["batch_id"] == "batch-demo"
        assert result["interaction_id"] == "IMS-DEMO-002"
        assert result["call_id"] == "call-demo-2"
        assert result["status"] == "completed"
        assert result["is_mock"] is False
        assert result["rule_release_id"] == "categories:1"
        assert result["score_owner"] == "ai"
        assert result["scoring_model"] == "category_rule"

        summary = result["summary"]
        golden_summary = golden_result["summary"]
        assert set(summary) == set(golden_summary) - {"work_order_ticket"}
        assert "work_order_ticket" not in summary
        assert summary["agent_name"] == "agent-demo"
        assert summary["team_name"] == "示例团队"
        assert summary["channel"] == "Phone"
        assert summary["ticket_type"] == "Interaction"
        assert summary["short_description"] == "邮箱无法登录"
        assert summary["interaction_id"] == "IMS-DEMO-002"
        assert summary["total_score"] == 80.0
        assert summary["final_grade"] == "一般"
        assert summary["ai_summary"] == DEFAULT_REPORT_SUMMARY_DRAFT["ai_summary"]

        assert result["work_order"] == golden_result["work_order"]
        assert result["work_order_detail"] == {"interaction": task_input["interaction"]}
        assert result["related_tickets"] == []
        assert result["transcript_segments"] == []
        assert result["consistency_checks"] == [DEFAULT_REPORT_SUMMARY_CHECK]
        assert result["recording"] == {
            "id": "call-demo-2",
            "call_id": "call-demo-2",
            "url": "https://storage.example.com/recording-2.mp3",
            "duration_seconds": 45,
        }
        assert result["call_record"] == {
            "external_call_id": "call-demo-2",
            "agent_name": "agent-demo",
            "channel": "Phone",
            "duration_seconds": 45,
        }
        assert result["improvement_advice"] == DEFAULT_REPORT_SUMMARY_DRAFT["improvement_advice"]
        assert result["rule_results"] == golden_result["rule_results"]
        assert len(result["category_results"]) == 1
        category_result = result["category_results"][0]
        assert category_result["category_id"] == "cat-demo"
        assert category_result["score"] == 80.0
        assert category_result["passed"] is True
        assert category_result["status"] == "scored"
        assert category_result["reason"] == "规则整体执行较好"

        scoring = result["scoring"]
        golden_scoring = golden_result["scoring"]
        assert set(scoring) == set(golden_scoring)
        assert set(scoring["knowledge_consistency"]) == set(golden_scoring["knowledge_consistency"])
        assert set(scoring["ticket_consistency"]) == set(golden_scoring["ticket_consistency"])
        assert scoring["total_score"] == 80.0
        assert scoring["ai_score"] == 80.0
        assert scoring["final_grade"] == "一般"
        assert scoring["dimension_scores"] == {"服务规范": 80.0}
        assert scoring["risks"] == []
        assert scoring["status"] == "scored"
        assert scoring["knowledge_consistency"]["status"] == "insufficient"
        assert scoring["ticket_consistency"] == DEFAULT_REPORT_SUMMARY_DRAFT["ticket_consistency"]
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc02_unknown_job_returns_business_40401() -> None:
    """S1：未知 job_id 回契约业务码 40401（HTTP 200，非裸 404）。"""
    missing_job = f"qc-missing-{uuid.uuid4().hex[:12]}"
    path = f"/v1/qc/jobs/{missing_job}"
    response = await call("GET", path, headers=_signed_headers("GET", path))
    assert response.status_code == 200
    assert "x-idempotent-replay" not in response.headers
    assert response.json() == {"code": 40401, "message": "任务不存在", "data": None}


@requires_db
async def test_qc02_branches_queued_running_failed_succeeded(monkeypatch) -> None:
    """S1：qc02 四态分支投影（queued/running 仅基础字段、failed 带错误码、succeeded 带完整 result）。"""
    from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema
    from app.modules.voice.qc_job.service import VoiceQcJobService

    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    service = VoiceQcJobService()
    queued_job = f"qc-queued-{uuid.uuid4().hex[:10]}"
    running_job = f"qc-running-{uuid.uuid4().hex[:10]}"
    failed_job = f"qc-failed-{uuid.uuid4().hex[:10]}"
    succeeded_job = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        for job_id in (queued_job, running_job, failed_job):
            await service.accept_job(
                VoiceQcJobCreateSchema(
                    job_id=job_id,
                    batch_id=f"batch-{job_id}",
                    result_id=f"result-{job_id}",
                    interaction_id="IMS-DEMO-001",
                    call_id="call-demo",
                    bus_team_id=5,
                    callback_url=CALLBACK_URL,
                    interaction={
                        "ticket_id": "IMS-DEMO-001",
                        "close_time": "2026-11-23T09:30:00",
                    },
                )
            )
        assert await service.mark_running(running_job, attempt=1)
        assert await service.fail(
            failed_job,
            attempt=1,
            error_code="LLM_FAILED",
            error_message="规则执行失败：模型服务不可用",
        )
        accepted = await _post_qc(_body(_qc_batch_payload(succeeded_job)))
        assert accepted.status_code == 200
        assert accepted.json()["data"] == {"accepted": 1, "rejected": []}
        rows = await _fetch_qc_rows(succeeded_job)
        terminal = _callback_requests(outbound, status="succeeded")[0]

        async def _get(job_id: str) -> httpx.Response:
            """S1：带签名执行 qc02 查询。"""
            path = f"/v1/qc/jobs/{job_id}"
            return await call("GET", path, headers=_signed_headers("GET", path))

        queued_response = await _get(queued_job)
        assert queued_response.status_code == 200
        assert "x-idempotent-replay" not in queued_response.headers
        assert queued_response.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "job_id": queued_job,
                "result_id": f"result-{queued_job}",
                "batch_id": f"batch-{queued_job}",
                "interaction_id": "IMS-DEMO-001",
                "status": "queued",
            },
        }
        running_response = await _get(running_job)
        assert running_response.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "job_id": running_job,
                "result_id": f"result-{running_job}",
                "batch_id": f"batch-{running_job}",
                "interaction_id": "IMS-DEMO-001",
                "status": "running",
            },
        }
        failed_response = await _get(failed_job)
        assert failed_response.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "job_id": failed_job,
                "result_id": f"result-{failed_job}",
                "batch_id": f"batch-{failed_job}",
                "interaction_id": "IMS-DEMO-001",
                "status": "failed",
                "error_code": "LLM_FAILED",
                "error_message": "规则执行失败：模型服务不可用",
            },
        }
        succeeded_response = await _get(succeeded_job)
        assert succeeded_response.status_code == 200
        assert "x-idempotent-replay" not in succeeded_response.headers
        succeeded_body = succeeded_response.json()
        assert succeeded_body["code"] == 200
        assert succeeded_body["message"] == "success"
        data = succeeded_body["data"]
        assert set(data) == {
            "job_id",
            "result_id",
            "batch_id",
            "interaction_id",
            "status",
            "progress",
            "result",
        }
        assert data["job_id"] == succeeded_job
        assert data["result_id"] == f"result-{succeeded_job}"
        assert data["batch_id"] == f"batch-{succeeded_job}"
        assert data["interaction_id"] == "IMS-DEMO-001"
        assert data["status"] == "succeeded"
        assert data["progress"] == 100
        assert data["result"] == terminal["body"]["result"]
        assert data["result"] == rows["report"].payload
    finally:
        await _cleanup_qc_jobs([queued_job, running_job, failed_job, succeeded_job])


@requires_db
async def test_qc02_idempotency_event_scope_and_request_id_fallback(monkeypatch) -> None:
    """S1：qc02 可选 query 走 event 域幂等（event_id 优先、退化 request_id）；同 ID 异 path 409。"""
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.modules.system.idempotency.model import SystemIdempotencyModel

    _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    event_id = f"evt-{uuid.uuid4().hex[:12]}"
    request_id = f"req-{uuid.uuid4().hex[:12]}"
    missing_event = f"evt-{uuid.uuid4().hex[:12]}"
    path = f"/v1/qc/jobs/{job_id}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        event_query = f"event_id={event_id}"
        first_event = await call(
            "GET",
            f"{path}?{event_query}",
            headers=_signed_headers("GET", path, query=event_query),
        )
        assert first_event.status_code == 200
        assert "x-idempotent-replay" not in first_event.headers
        assert first_event.json()["data"]["status"] == "succeeded"
        replayed_event = await call(
            "GET",
            f"{path}?{event_query}",
            headers=_signed_headers("GET", path, query=event_query),
        )
        assert replayed_event.status_code == 200
        assert replayed_event.headers.get("x-idempotent-replay") == "true"
        assert replayed_event.json() == first_event.json()

        request_query = f"request_id={request_id}"
        first_request = await call(
            "GET",
            f"{path}?{request_query}",
            headers=_signed_headers("GET", path, query=request_query),
        )
        assert first_request.status_code == 200
        assert "x-idempotent-replay" not in first_request.headers
        assert first_request.json() == first_event.json()
        replayed_request = await call(
            "GET",
            f"{path}?{request_query}",
            headers=_signed_headers("GET", path, query=request_query),
        )
        assert replayed_request.status_code == 200
        assert replayed_request.headers.get("x-idempotent-replay") == "true"
        assert replayed_request.json() == first_request.json()

        other_path = f"/v1/qc/jobs/{job_id}-other"
        conflict = await call(
            "GET",
            f"{other_path}?{event_query}",
            headers=_signed_headers("GET", other_path, query=event_query),
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == contract_errors.IDEMPOTENCY_CONFLICT

        missing_path = f"/v1/qc/jobs/qc-missing-{uuid.uuid4().hex[:12]}"
        missing_query = f"event_id={missing_event}"
        first_missing = await call(
            "GET",
            f"{missing_path}?{missing_query}",
            headers=_signed_headers("GET", missing_path, query=missing_query),
        )
        assert first_missing.status_code == 200
        assert "x-idempotent-replay" not in first_missing.headers
        assert first_missing.json() == {"code": 40401, "message": "任务不存在", "data": None}
        replayed_missing = await call(
            "GET",
            f"{missing_path}?{missing_query}",
            headers=_signed_headers("GET", missing_path, query=missing_query),
        )
        assert replayed_missing.status_code == 200
        assert replayed_missing.headers.get("x-idempotent-replay") == "true"
        assert replayed_missing.json() == first_missing.json()

        async with async_session_factory() as session:
            idempotency_rows = list(
                (
                    await session.execute(
                        select(SystemIdempotencyModel).where(
                            SystemIdempotencyModel.biz_id.in_(
                                [event_id, request_id, missing_event]
                            )
                        )
                    )
                ).scalars()
            )
        assert {row.biz_id: row.scope for row in idempotency_rows} == {
            event_id: "event",
            request_id: "event",
            missing_event: "event",
        }
    finally:
        await _cleanup_qc_jobs([job_id], event_id, request_id, missing_event)


def _qc_job_create_schema(job_id: str, *, options: dict[str, Any] | None = None) -> Any:
    """按 qc01 投影口径构造预置任务的入库字段（与 controller 受理时一致）。"""
    from app.modules.voice.qc_job.schema import VoiceQcJobCreateSchema

    payload = _qc_batch_payload(job_id)
    job = payload["jobs"][0]
    task_input = job["input"]
    return VoiceQcJobCreateSchema(
        job_id=job_id,
        batch_id=payload["batch_id"],
        result_id=job["result_id"],
        interaction_id=job["interaction_id"],
        call_id=job["call_id"],
        bus_team_id=task_input["bus_team_id"],
        callback_url=payload["callback_url"],
        tickets=task_input["tickets"],
        interaction=task_input["interaction"],
        assignment_context=task_input["assignment_context"],
        recording=task_input["recording"],
        options=task_input["options"] if options is None else options,
        scoring_policy=task_input["scoring_policy"],
    )


async def _preset_qc_job(
    job_id: str,
    *,
    status: str = "running",
    attempt: int = 1,
    options: dict[str, Any] | None = None,
    transcript: str | None = None,
    rule_release_id: str | None = None,
    rule_set_snapshot: dict[str, Any] | None = None,
) -> None:
    """预置一条未终态任务行（模拟进程中断现场），不触发流水线。"""
    from sqlalchemy import update

    from app.core.database import async_session_factory
    from app.modules.voice.qc_job.model import VoiceQcJobModel
    from app.modules.voice.qc_job.service import VoiceQcJobService

    await VoiceQcJobService().accept_job(_qc_job_create_schema(job_id, options=options))
    async with async_session_factory() as session, session.begin():
        await session.execute(
            update(VoiceQcJobModel)
            .where(VoiceQcJobModel.job_id == job_id)
            .values(
                status=status,
                attempt=attempt,
                transcript=transcript,
                rule_release_id=rule_release_id,
                rule_set_snapshot=copy.deepcopy(rule_set_snapshot),
            )
        )


async def _copy_step_rows(
    job_id: str,
    source_steps: list[Any],
    *,
    attempt: int = 1,
    up_to: int | None = None,
) -> None:
    """把基线任务的步骤台账克隆到预置任务上（含续跑快照），模拟半途中断现场。"""
    from app.core.database import async_session_factory
    from app.modules.voice.qc_step.model import VoiceQcStepModel

    selected = source_steps if up_to is None else source_steps[:up_to]
    async with async_session_factory() as session, session.begin():
        for row in selected:
            session.add(
                VoiceQcStepModel(
                    job_id=job_id,
                    attempt=attempt,
                    step=row.step,
                    seq=row.seq,
                    status=row.status,
                    output=copy.deepcopy(row.output),
                    error_code=row.error_code,
                    error_message=row.error_message,
                    started_time=row.started_time,
                    finished_time=row.finished_time,
                )
            )


async def _copy_result_and_report(
    job_id: str, baseline_rows: dict[str, Any], *, result_id: str
) -> None:
    """把基线任务的结果与报告克隆到预置任务上（模拟已落库的 aggregate / build_report）。"""
    from app.core.database import async_session_factory
    from app.modules.voice.qc_report.model import VoiceQcReportModel
    from app.modules.voice.qc_result.model import VoiceQcResultModel

    source_result = baseline_rows["result"]
    source_report = baseline_rows["report"]
    async with async_session_factory() as session, session.begin():
        session.add(
            VoiceQcResultModel(
                job_id=job_id,
                result_id=result_id,
                status=source_result.status,
                scoring_status=source_result.scoring_status,
                total_score=source_result.total_score,
                final_grade=source_result.final_grade,
                rule_results=copy.deepcopy(source_result.rule_results),
                category_results=copy.deepcopy(source_result.category_results),
                summary=copy.deepcopy(source_result.summary),
                related_tickets=copy.deepcopy(source_result.related_tickets),
                defects=copy.deepcopy(source_result.defects),
                risks=copy.deepcopy(source_result.risks),
                undetermined=copy.deepcopy(source_result.undetermined),
                improvement_advice=source_result.improvement_advice,
                consistency_checks=copy.deepcopy(source_result.consistency_checks),
                review_status=source_result.review_status,
            )
        )
        session.add(
            VoiceQcReportModel(
                job_id=job_id,
                report_id=f"report-{job_id}",
                result_id=result_id,
                interaction_id=source_report.interaction_id,
                bus_team_id=source_report.bus_team_id,
                payload=copy.deepcopy(source_report.payload),
            )
        )


async def _insert_running_step(
    job_id: str, *, step: str, seq: int, started_time: datetime, attempt: int = 1
) -> None:
    """直接落一行卡在 running 的步骤台账（看门狗用例的超时现场）。"""
    from app.core.database import async_session_factory
    from app.modules.voice.qc_step.model import VoiceQcStepModel

    async with async_session_factory() as session, session.begin():
        session.add(
            VoiceQcStepModel(
                job_id=job_id,
                attempt=attempt,
                step=step,
                seq=seq,
                status="running",
                started_time=started_time,
                finished_time=None,
            )
        )


async def _trigger_qc_startup_recovery() -> None:
    """走真实启动步骤表里的「中断质检任务续跑」入口，不直接调内部恢复函数。"""
    from app.startup import STARTUP_STEPS, run_startup

    step = next(item for item in STARTUP_STEPS if item.name == "中断质检任务续跑")
    await run_startup([step])


async def _get_qc_status(job_id: str) -> httpx.Response:
    """S1：带签名执行 qc02 状态查询。"""
    path = f"/v1/qc/jobs/{job_id}"
    return await call("GET", path, headers=_signed_headers("GET", path))


@requires_db
async def test_qc07_resume_skips_completed_steps_and_runs_from_breakpoint(monkeypatch) -> None:
    """S1+S2+S3：预置前五步台账与冻结快照，启动清扫从 aggregate 续跑、不重做已完成步骤。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    baseline_id = f"qc-base-{uuid.uuid4().hex[:10]}"
    resume_id = f"qc-resume-{uuid.uuid4().hex[:10]}"
    try:
        baseline_response = await _post_qc(_body(_qc_batch_payload(baseline_id)))
        assert baseline_response.status_code == 200
        assert baseline_response.json()["data"] == {"accepted": 1, "rejected": []}
        baseline_rows = await _fetch_qc_rows(baseline_id)
        baseline_job = baseline_rows["job"]
        assert baseline_job.status == "succeeded"

        outbound.clear()
        events.clear()
        events.llm_calls.clear()
        events.summary_calls.clear()

        await _preset_qc_job(
            resume_id,
            status="running",
            attempt=1,
            transcript=baseline_job.transcript,
            rule_release_id=baseline_job.rule_release_id,
            rule_set_snapshot=baseline_job.rule_set_snapshot,
        )
        await _copy_step_rows(resume_id, baseline_rows["steps"], attempt=1, up_to=5)

        await _trigger_qc_startup_recovery()

        rows = await _fetch_qc_rows(resume_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        assert job.error_code is None and job.error_message is None
        assert job.finished_time is not None
        assert job.rule_release_id == baseline_job.rule_release_id
        assert job.rule_set_snapshot == baseline_job.rule_set_snapshot

        old_steps = [step for step in rows["steps"] if step.attempt == 1]
        new_steps = [step for step in rows["steps"] if step.attempt == 2]
        assert [step.step for step in old_steps] == list(VOICE_QC_STEPS[:5])
        assert [step.step for step in new_steps] == list(VOICE_QC_STEPS[5:])
        assert [step.seq for step in new_steps] == [6, 7, 8]
        assert all(step.status == "succeeded" for step in new_steps)
        assert new_steps[0].output == baseline_rows["steps"][5].output
        assert new_steps[1].output == {
            "report_id": f"report-{resume_id}",
            "ticket_count": 1,
        }
        assert new_steps[2].output == {
            "callback_status": "succeeded",
            "response_code": 200,
        }

        assert _catalog_requests(outbound) == []
        assert _callback_requests(outbound, status="accepted") == []
        assert _callback_requests(outbound, status="running") == []
        terminal = _callback_requests(outbound, status="succeeded", job_id=resume_id)
        assert len(terminal) == 1
        assert len(outbound) == 1
        assert events == [
            {"scene": "qc-report-summary"},
            {"render": {"language": "zh-CN"}},
        ]
        assert events.llm_calls == []
        assert len(events.summary_calls) == 1
        assert _ledger_kinds(rows) == [("succeeded", "succeeded", 1)]

        base_result = baseline_rows["result"]
        result = rows["result"]
        assert result is not None
        assert result.result_id == f"result-{resume_id}"
        assert result.status == base_result.status
        assert result.scoring_status == base_result.scoring_status
        assert float(result.total_score) == float(base_result.total_score)
        assert result.final_grade == base_result.final_grade
        assert result.rule_results == base_result.rule_results
        assert result.category_results == base_result.category_results
        report = rows["report"]
        assert report is not None
        assert report.report_id == f"report-{resume_id}"
        assert report.result_id == f"result-{resume_id}"
        assert report.payload["job_id"] == resume_id
        assert report.payload["rule_results"] == base_result.rule_results
    finally:
        await _cleanup_qc_jobs([baseline_id, resume_id])


@requires_db
async def test_qc07_resume_all_steps_done_only_completes_without_duplicate_work(monkeypatch) -> None:
    """S1+S2：八步台账与结果/报告都在时，续跑只收尾任务、不新增步骤行也不重发回调。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    baseline_id = f"qc-base-{uuid.uuid4().hex[:10]}"
    resume_id = f"qc-resume-{uuid.uuid4().hex[:10]}"
    try:
        baseline_response = await _post_qc(_body(_qc_batch_payload(baseline_id)))
        assert baseline_response.status_code == 200
        baseline_rows = await _fetch_qc_rows(baseline_id)
        baseline_job = baseline_rows["job"]
        assert baseline_job.status == "succeeded"
        outbound.clear()

        await _preset_qc_job(
            resume_id,
            status="running",
            attempt=1,
            transcript=baseline_job.transcript,
            rule_release_id=baseline_job.rule_release_id,
            rule_set_snapshot=baseline_job.rule_set_snapshot,
        )
        await _copy_step_rows(resume_id, baseline_rows["steps"], attempt=1)
        await _copy_result_and_report(
            resume_id, baseline_rows, result_id=f"result-{resume_id}"
        )

        await _trigger_qc_startup_recovery()

        rows = await _fetch_qc_rows(resume_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        assert job.error_code is None and job.error_message is None
        assert job.finished_time is not None
        assert [step.attempt for step in rows["steps"]] == [1] * len(VOICE_QC_STEPS)
        assert [step.step for step in rows["steps"]] == list(VOICE_QC_STEPS)
        assert all(step.finished_time is not None for step in rows["steps"])
        assert outbound == []
        assert rows["ledgers"] == []
    finally:
        await _cleanup_qc_jobs([baseline_id, resume_id])


@requires_db
async def test_qc07_watchdog_marks_stalled_running_job_failed_with_configurable_timeout(
    monkeypatch,
) -> None:
    """S1：qc02 惰性看门狗按可配置阈值把 running 超时步骤与任务改判 JOB_TIMEOUT。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    stalled_step = VOICE_QC_STEPS[2]
    try:
        await _preset_qc_job(job_id, status="running", attempt=1)
        await _insert_running_step(
            job_id,
            step=stalled_step,
            seq=3,
            started_time=datetime.now(UTC) - timedelta(hours=2),
        )

        monkeypatch.setattr(settings, "QC_STEP_STALL_SECONDS", 10**6)
        not_timed_out = await _get_qc_status(job_id)
        assert not_timed_out.status_code == 200
        assert not_timed_out.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "job_id": job_id,
                "result_id": f"result-{job_id}",
                "batch_id": f"batch-{job_id}",
                "interaction_id": "IMS-DEMO-001",
                "status": "running",
            },
        }
        rows = await _fetch_qc_rows(job_id)
        assert rows["job"].status == "running"
        assert rows["steps"][0].status == "running"
        assert rows["steps"][0].error_code is None

        monkeypatch.setattr(settings, "QC_STEP_STALL_SECONDS", 60.0)
        timed_out = await _get_qc_status(job_id)
        assert timed_out.status_code == 200
        assert timed_out.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "job_id": job_id,
                "result_id": f"result-{job_id}",
                "batch_id": f"batch-{job_id}",
                "interaction_id": "IMS-DEMO-001",
                "status": "failed",
                "error_code": "JOB_TIMEOUT",
                "error_message": "任务执行超时，请稍后重推",
            },
        }
        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "failed"
        assert job.attempt == 1
        assert job.error_code == "JOB_TIMEOUT"
        assert job.error_message == "任务执行超时，请稍后重推"
        assert job.finished_time is not None
        step = rows["steps"][0]
        assert step.step == stalled_step
        assert step.status == "failed"
        assert step.error_code == "JOB_TIMEOUT"
        assert step.error_message == (
            f"步骤「{stalled_step}」超过 1 分钟无任何进展，已判定为超时。"
        )
        assert step.finished_time is not None
        assert outbound == []
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc07_concurrent_startup_recovery_claims_job_once(monkeypatch) -> None:
    """S1+S2：两路启动清扫并发抢同一 task 时只一路抢占成功，另一路退避，台账不重复。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    baseline_id = f"qc-base-{uuid.uuid4().hex[:10]}"
    resume_id = f"qc-resume-{uuid.uuid4().hex[:10]}"
    try:
        baseline_response = await _post_qc(_body(_qc_batch_payload(baseline_id)))
        assert baseline_response.status_code == 200
        baseline_rows = await _fetch_qc_rows(baseline_id)
        baseline_job = baseline_rows["job"]
        assert baseline_job.status == "succeeded"
        outbound.clear()
        events.clear()
        events.llm_calls.clear()
        events.summary_calls.clear()

        await _preset_qc_job(
            resume_id,
            status="running",
            attempt=1,
            transcript=baseline_job.transcript,
            rule_release_id=baseline_job.rule_release_id,
            rule_set_snapshot=baseline_job.rule_set_snapshot,
        )
        await _copy_step_rows(resume_id, baseline_rows["steps"], attempt=1, up_to=5)

        await asyncio.gather(
            _trigger_qc_startup_recovery(), _trigger_qc_startup_recovery()
        )

        rows = await _fetch_qc_rows(resume_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        new_steps = [step for step in rows["steps"] if step.attempt == 2]
        assert [step.step for step in new_steps] == list(VOICE_QC_STEPS[5:])
        assert [step.seq for step in new_steps] == [6, 7, 8]
        assert len(_callback_requests(outbound, status="succeeded", job_id=resume_id)) == 1
        assert len(outbound) == 1
        assert _ledger_kinds(rows) == [("succeeded", "succeeded", 1)]
        assert _catalog_requests(outbound) == []
        assert events.llm_calls == []
    finally:
        await _cleanup_qc_jobs([baseline_id, resume_id])


@requires_db
async def test_qc07_resume_preserves_test_only_flag_and_behavior(monkeypatch) -> None:
    """S1+S2：回测任务（test_only=true）续跑路径与正式任务一致，options 标记不被清扫改写。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    baseline_id = f"qc-base-{uuid.uuid4().hex[:10]}"
    resume_id = f"qc-resume-{uuid.uuid4().hex[:10]}"
    options = {
        "language": "zh-CN",
        "asr": "ai",
        "rerun": False,
        "reason": None,
        "trigger": "manual",
        "test_only": True,
    }
    try:
        baseline_response = await _post_qc(_body(_qc_batch_payload(baseline_id)))
        assert baseline_response.status_code == 200
        baseline_rows = await _fetch_qc_rows(baseline_id)
        baseline_job = baseline_rows["job"]
        assert baseline_job.status == "succeeded"
        outbound.clear()
        events.clear()
        events.llm_calls.clear()
        events.summary_calls.clear()

        await _preset_qc_job(
            resume_id,
            status="running",
            attempt=1,
            options=options,
            transcript=baseline_job.transcript,
            rule_release_id=baseline_job.rule_release_id,
            rule_set_snapshot=baseline_job.rule_set_snapshot,
        )
        await _copy_step_rows(resume_id, baseline_rows["steps"], attempt=1, up_to=5)

        await _trigger_qc_startup_recovery()

        rows = await _fetch_qc_rows(resume_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        assert job.options == options
        assert job.options["test_only"] is True
        new_steps = [step for step in rows["steps"] if step.attempt == 2]
        assert [step.step for step in new_steps] == list(VOICE_QC_STEPS[5:])
        assert all(step.status == "succeeded" for step in new_steps)
        assert rows["result"] is not None
        assert rows["report"] is not None
        assert len(outbound) == 1
        assert _catalog_requests(outbound) == []
    finally:
        await _cleanup_qc_jobs([baseline_id, resume_id])


@requires_db
async def test_qc07_nonfatal_step_failure_is_skipped_and_job_still_succeeds(monkeypatch) -> None:
    """S1+S2+S3：非致命步骤（dispatch_callback）抛非契约异常只记步骤 failed，任务继续收尾成功。"""
    outbound = _stub_gsi_contract(
        monkeypatch,
        callback_responses=[
            httpx.Response(200, json={"code": 200, "message": "success"}),
            httpx.Response(200, json={"code": 200, "message": "success"}),
            RuntimeError("callback transport down"),
        ],
    )
    _stub_qc_scene(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.error_code is None and job.error_message is None
        assert job.finished_time is not None
        steps = rows["steps"]
        assert [step.step for step in steps] == list(VOICE_QC_STEPS)
        assert [step.status for step in steps] == [
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "succeeded",
            "failed",
        ]
        last = steps[-1]
        assert last.error_code == "INTERNAL_ERROR"
        assert "callback transport down" in (last.error_message or "")
        assert rows["result"] is not None
        assert rows["report"] is not None
        assert len(_callback_requests(outbound, status="accepted")) == 1
        assert len(_callback_requests(outbound, status="running")) == 1

        status_response = await _get_qc_status(job_id)
        assert status_response.status_code == 200
        data = status_response.json()["data"]
        assert data["status"] == "succeeded"
        assert data["result"]["job_id"] == job_id
    finally:
        await _cleanup_qc_jobs([job_id])


QC_RULE_TEST_PATH = "/v1/qc/rules/test"
QC06_INTERACTION_ID = "IMS-DEMO-001"
QC06_JOB_ID = f"qc06-{QC06_INTERACTION_ID}"


def _rule_test_interaction() -> dict[str, Any]:
    """06 主工单快照（全 16 键，可空键也显式给值或 null）。"""
    return {
        "id": 1001,
        "ticket_id": QC06_INTERACTION_ID,
        "creator_id": "creator-demo",
        "state": "Closed",
        "contact_type": "Phone",
        "create_time": "2026-11-23T09:00:00",
        "creator_name": "示例创建人",
        "short_description": "VPN连接异常",
        "requestor_id": "requestor-demo",
        "location": "上海",
        "solution": "重建VPN连接后恢复",
        "owned_by": "support-demo",
        "assigned_id": "agent-demo",
        "work_notes": "核实用户网络状态，重置VPN连接并确认恢复。",
        "call_id": "call-demo",
        "bus_team_id": 5,
    }


def _rule_test_ticket(
    *,
    ticket_id: str = "INC-DEMO-001",
    ticket_type: str = "Incident",
    record_id: int = 2001,
    detail_id: int = 3001,
) -> dict[str, Any]:
    """06 子单快照（全 37 键，含 details 数组）。"""
    return {
        "id": record_id,
        "ticket_id": ticket_id,
        "short_description": "VPN连接异常",
        "category_1": "网络",
        "category_2": "远程访问",
        "category_3": "VPN",
        "category_4": "连接失败",
        "location": "上海",
        "priority": "P2",
        "contact_type": "Phone",
        "state": "Closed Complete",
        "assignment_group": "Service Desk",
        "reopen_count": 0,
        "reassign_count": 1,
        "first_contact_resolution": True,
        "parent_incident": None,
        "ticket_type": ticket_type,
        "is_overdue": False,
        "overdue_by": None,
        "requestor_id": "requestor-demo",
        "requestor_name": "示例申请人",
        "assigned_to": "示例座席",
        "resolved_duration": 1500,
        "resolved_by": "agent-demo",
        "resolved_time": "2026-11-23T09:25:00",
        "owned_by": "support-demo",
        "creator_id": "creator-demo",
        "creator_name": "示例创建人",
        "create_time": "2026-11-23T09:00:00",
        "overdue_time": None,
        "closed_by": "agent-demo",
        "close_time": "2026-11-23T09:30:00",
        "updated_time": "2026-11-23T09:30:00",
        "updated_by": "agent-demo",
        "assigned_id": "agent-demo",
        "bus_team_id": 5,
        "details": [
            {
                "tickets_detail_id": detail_id,
                "tickets_id": record_id,
                "solution_kb_id": "KB-0000046",
                "work_notes": "确认网络正常，清除旧会话并重建VPN连接。",
                "description": "用户连接VPN时提示连接超时，无法访问内网。",
                "solution": "重置VPN会话并重新登录，用户确认内网可正常访问。",
                "conversation": "用户确认问题已解决",
                "ext_prop": "{\"source\":\"demo\"}",
                "call_id": "call-demo",
            }
        ],
    }


def _rule_test_recording() -> dict[str, Any]:
    """06 录音快照（全 24 键）。"""
    return {
        "id": 4001,
        "call_id": "call-demo",
        "ticket_id": "INC-DEMO-001",
        "interaction_id": QC06_INTERACTION_ID,
        "udesk_url": "https://recording.example.com/call-demo.mp3",
        "oss_key": "qc/recordings/call-demo.mp3",
        "oss_url": "https://storage.example.com/recording.mp3",
        "storage_type": "obs",
        "status": "ready",
        "duration_sec": 60,
        "size_bytes": 960000,
        "agent_name": "示例座席",
        "customer_number": "00000000000",
        "call_begin_at": "2026-11-23 09:10:00",
        "call_end_at": "2026-11-23 09:11:00",
        "detail_json": "{\"call_id\":\"call-demo\",\"direction\":\"inbound\"}",
        "error_message": None,
        "retry_count": 0,
        "next_retry_at": None,
        "downloaded_at": "2026-11-23T09:12:00",
        "created_at": "2026-11-23T09:11:30",
        "updated_at": "2026-11-23T09:12:00",
        "url": "https://storage.example.com/recording.mp3",
    }


def _fixed_rule_config(
    *,
    field: str = "short_description",
    value: str = "VPN",
    scenarios: list[str] | None = None,
    judge: str = "contains",
) -> dict[str, Any]:
    """固定规则配置：单组单行，默认在子单主题里查 VPN。"""
    return {
        "kind": "fixed",
        "team_id": 5,
        "category": "cat-demo",
        "name": "固定规则示例",
        "scenarios": scenarios if scenarios is not None else ["Incident"],
        "thresholds": {"improve": 60, "pass": 70},
        "groups": [
            {
                "logic": "AND",
                "rows": [
                    {
                        "standard_id": 1,
                        "category": "cat-demo",
                        "channel": "Phone",
                        "target": "工单",
                        "field": field,
                        "judge": judge,
                        "value": value,
                        "logic": "AND",
                    }
                ],
            }
        ],
    }


def _custom_rule_config(
    *,
    content: str = "检查主题是否说明故障现象、工作备注是否记录处理步骤、解决方案是否记录处理结果。",
) -> dict[str, Any]:
    """自主规则配置：path.field 覆盖子单主题、工作备注与解决方案。"""
    return {
        "kind": "custom",
        "team_id": 5,
        "category": "cat-demo",
        "name": "问题处理记录完整性",
        "scenarios": ["Incident", "Request"],
        "thresholds": {"improve": 60, "pass": 70},
        "path": {
            "channel": "Phone",
            "target": "工单",
            "field": ["short_description", "work_notes", "solution"],
        },
        "content": content,
    }


def _ai_rule_config(
    *,
    prompt: str = "检查座席是否核实问题已解决。",
    data_scope: list[str] | None = None,
) -> dict[str, Any]:
    """AI 规则配置：默认数据范围为工单全部字段 + 通话录音。"""
    return {
        "kind": "ai",
        "team_id": 5,
        "category": "cat-demo",
        "name": "AI自定义规则示例",
        "scenarios": ["Incident", "Request"],
        "thresholds": {"improve": 60, "pass": 70},
        "dataScope": data_scope if data_scope is not None else ["工单全部字段", "通话录音"],
        "prompt": prompt,
    }


def _rule_test_payload(
    config: dict[str, Any],
    *,
    interaction_id: str = QC06_INTERACTION_ID,
    tickets: list[dict[str, Any]] | None = None,
    recordings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按 v3「单规则测试完整请求示例」形状构造 qc06 请求正文。"""
    return {
        "interaction_id": interaction_id,
        "config": config,
        "input": {
            "interaction_id": interaction_id,
            "interaction": _rule_test_interaction(),
            "tickets": tickets if tickets is not None else [_rule_test_ticket()],
            "recordings": recordings if recordings is not None else [_rule_test_recording()],
        },
    }


async def _post_rule_test(payload: dict[str, Any]) -> httpx.Response:
    """S1：带五头签名打 qc06 单规则试跑。"""
    body = _body(payload)
    return await call(
        "POST",
        QC_RULE_TEST_PATH,
        body=body,
        headers=_signed_headers("POST", QC_RULE_TEST_PATH, body=body),
    )


async def _cleanup_rule_test_idempotency() -> None:
    """删掉 qc08 试跑在 request 域留下的幂等台账（含无 request_id 时的派生键）。"""
    from sqlalchemy import delete

    from app.core.database import async_session_factory
    from app.modules.system.idempotency.model import SystemIdempotencyModel

    async with async_session_factory() as session:
        await session.execute(
            delete(SystemIdempotencyModel).where(
                SystemIdempotencyModel.scope == "request",
                SystemIdempotencyModel.biz_id.like("qc-rule-test:%"),
            )
        )
        await session.commit()


@requires_db
async def test_qc08_custom_rule_scored_shape_and_scene_reuse(monkeypatch) -> None:
    """S1+S2+S3：custom 试跑命中 scored，证据收敛为契约形状，判定走 qc-rule-judge 场景。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {
                "status": "scored",
                "raw_score": 80,
                "reason": "包含问题对象和故障现象",
                "evidence": [
                    {
                        "source_type": "ticket_field",
                        "text": "INC-DEMO-001 主题：VPN连接异常",
                        "field_name": "short_description",
                        "field_value": "VPN连接异常",
                    },
                    {
                        "source_type": "audio",
                        "text": "座席核实网络状态",
                        "time_label": "00:12-00:20",
                        "started_at_seconds": 12,
                        "ended_at_seconds": 20,
                        "transcript_text": "已为您重置VPN连接",
                    },
                    {
                        "source_type": "knowledge",
                        "text": "知识证据不产出",
                        "knowledge_id": "K-1",
                        "knowledge_resource_id": "R-1",
                        "knowledge_resource_type": "KNOWLEDGE",
                    },
                ],
            }
        ],
    )
    payload = _rule_test_payload(_custom_rule_config())
    try:
        response = await _post_rule_test(payload)
        assert response.status_code == 200
        assert response.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "status": "scored",
                "raw_score": 80.0,
                "reason": "包含问题对象和故障现象",
                "evidence": [
                    {
                        "source_type": "ticket_field",
                        "text": "INC-DEMO-001 主题：VPN连接异常",
                        "field_name": "short_description",
                        "field_value": "VPN连接异常",
                    },
                    {
                        "source_type": "audio",
                        "text": "座席核实网络状态",
                        "time_label": "00:12-00:20",
                        "started_at_seconds": 12,
                        "ended_at_seconds": 20,
                        "audio_url": "https://storage.example.com/recording.mp3",
                        "transcript_text": "已为您重置VPN连接",
                    },
                ],
            },
        }
        assert {"scene": "qc-rule-judge"} in events
        assert {"render": {"language": "zh-CN"}} in events
        assert len(events.llm_calls) == 1
        call_record = events.llm_calls[0]
        assert call_record["schema"] is rule_judge_module.RuleJudgement
        messages = call_record["messages"]
        assert messages[0].content == "规则判定骨架"
        llm_payload = json.loads(messages[1].content)
        assert llm_payload["rule"]["kind"] == "custom"
        assert llm_payload["rule"]["path"] == {"channel": "Phone", "target": "工单"}
        assert llm_payload["rule"]["content"] == _custom_rule_config()["content"]
        assert llm_payload["materials"]["fields"] == {
            "short_description": "VPN连接异常",
            "work_notes": "确认网络正常，清除旧会话并重建VPN连接。",
            "solution": "重置VPN会话并重新登录，用户确认内网可正常访问。",
        }
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_fixed_rule_four_branches_and_details_array(monkeypatch) -> None:
    """S1：fixed 试跑覆盖 scored(通过/未通过) / missing / not_applicable，并支持 details 数组路径。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    try:
        passed = await _post_rule_test(_rule_test_payload(_fixed_rule_config()))
        assert passed.status_code == 200
        assert passed.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "status": "scored",
                "raw_score": 100.0,
                "reason": "固定规则校验通过",
                "evidence": [],
            },
        }

        detail_field = await _post_rule_test(
            _rule_test_payload(_fixed_rule_config(field="details.work_notes", value="重建VPN连接"))
        )
        assert detail_field.status_code == 200
        assert detail_field.json()["data"]["status"] == "scored"
        assert detail_field.json()["data"]["raw_score"] == 100.0

        failed_check = await _post_rule_test(
            _rule_test_payload(_fixed_rule_config(value="不存在的关键词"))
        )
        assert failed_check.json()["data"] == {
            "status": "scored",
            "raw_score": 0.0,
            "reason": "固定规则未通过校验",
            "evidence": [],
        }

        missing = await _post_rule_test(
            _rule_test_payload(_fixed_rule_config(field="missing_field_xyz"))
        )
        assert missing.json()["data"] == {
            "status": "missing",
            "reason": "缺少判定字段：missing_field_xyz",
            "evidence": [],
        }

        not_applicable = await _post_rule_test(
            _rule_test_payload(_fixed_rule_config(scenarios=["Request"]))
        )
        assert not_applicable.json()["data"] == {
            "status": "not_applicable",
            "reason": "本次业务场景不涉及此规则",
            "evidence": [],
        }
        assert events.llm_calls == []
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_ai_rule_maps_missing_not_applicable_and_failed(monkeypatch) -> None:
    """S1+S2+S3：ai 试跑覆盖 scored / missing / not_applicable，模型异常与非法分值都投影为 failed。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {"status": "scored", "raw_score": 85, "reason": "规则判定通过", "evidence": []},
            {"status": "missing", "reason": "缺少必要业务依据，按 0 分计入分母", "evidence": []},
            {"status": "not_applicable", "reason": "工单场景 Email 不在规则范围内", "evidence": []},
            RuntimeError("model down"),
            {"status": "scored", "raw_score": None, "reason": "缺少分值"},
        ],
    )
    try:
        scored = await _post_rule_test(_rule_test_payload(_ai_rule_config(prompt="检查点1")))
        assert scored.status_code == 200
        assert "x-idempotent-replay" not in scored.headers
        assert scored.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "status": "scored",
                "raw_score": 85.0,
                "reason": "规则判定通过",
                "evidence": [],
            },
        }
        assert len(events.llm_calls) == 1
        llm_payload = json.loads(events.llm_calls[0]["messages"][1].content)
        assert llm_payload["rule"]["kind"] == "ai"
        assert llm_payload["rule"]["prompt"] == "检查点1"
        assert llm_payload["rule"]["dataScope"] == ["工单全部字段", "通话录音"]
        assert set(llm_payload["materials"]) == {"interaction", "tickets", "transcript", "recording"}
        assert llm_payload["materials"]["transcript"] == DEFAULT_TRANSCRIPT
        assert llm_payload["materials"]["recording"] == {
            "call_id": "call-demo",
            "url": "https://storage.example.com/recording.mp3",
            "duration_sec": 60,
        }

        missing = await _post_rule_test(_rule_test_payload(_ai_rule_config(prompt="检查点2")))
        assert missing.status_code == 200
        assert missing.json()["data"] == {
            "status": "missing",
            "reason": "缺少必要业务依据，按 0 分计入分母",
            "evidence": [],
        }

        not_applicable = await _post_rule_test(
            _rule_test_payload(_ai_rule_config(prompt="检查点3"))
        )
        assert not_applicable.status_code == 200
        assert not_applicable.json()["data"] == {
            "status": "not_applicable",
            "reason": "工单场景 Email 不在规则范围内",
            "evidence": [],
        }

        model_error = await _post_rule_test(_rule_test_payload(_ai_rule_config(prompt="检查点4")))
        assert model_error.status_code == 200
        assert model_error.json()["data"] == {
            "status": "failed",
            "reason": "规则执行失败：模型服务不可用",
            "evidence": [],
        }

        invalid_score = await _post_rule_test(
            _rule_test_payload(_ai_rule_config(prompt="检查点5"))
        )
        assert invalid_score.status_code == 200
        assert invalid_score.json()["data"] == {
            "status": "failed",
            "reason": "规则执行失败：模型服务不可用",
            "evidence": [],
        }

        assert len(events.llm_calls) == 5
        assert len(events.asr_client.calls) == 5
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_input_validation_errors_return_contract_error_and_release(monkeypatch) -> None:
    """S1：入参校验失败统一回 400 INVALID_REQUEST 错误体，且失败释放幂等预约不锁 409。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)

    missing_config = _rule_test_payload(_fixed_rule_config())
    missing_config.pop("config")

    outer_mismatch = _rule_test_payload(_fixed_rule_config())
    outer_mismatch["input"]["interaction_id"] = "IMS-OTHER"

    ticket_mismatch = _rule_test_payload(_fixed_rule_config())
    ticket_mismatch["input"]["interaction"]["ticket_id"] = "IMS-OTHER"

    fixed_without_groups = _fixed_rule_config()
    fixed_without_groups.pop("groups")

    custom_without_content = _custom_rule_config()
    custom_without_content.pop("content")

    ai_without_scope = _ai_rule_config()
    ai_without_scope.pop("dataScope")

    ticket_without_details = _rule_test_ticket()
    ticket_without_details.pop("details")

    detail_without_conversation = _rule_test_ticket()
    detail_without_conversation["details"][0].pop("conversation")

    input_with_extra = _rule_test_payload(_fixed_rule_config())
    input_with_extra["input"]["unexpected"] = "not-allowed"

    invalid_payloads: list[dict[str, Any]] = [
        missing_config,
        outer_mismatch,
        ticket_mismatch,
        _rule_test_payload(fixed_without_groups),
        _rule_test_payload(custom_without_content),
        _rule_test_payload(ai_without_scope),
        _rule_test_payload(
            _fixed_rule_config(),
            recordings=[_rule_test_recording(), _rule_test_recording()],
        ),
        input_with_extra,
        _rule_test_payload(_fixed_rule_config(), tickets=[ticket_without_details]),
        _rule_test_payload(_fixed_rule_config(), tickets=[detail_without_conversation]),
        _rule_test_payload(_fixed_rule_config(judge="between")),
    ]
    try:
        for invalid in invalid_payloads:
            response = await _post_rule_test(invalid)
            assert response.status_code == 400
            body = response.json()
            assert set(body) == {"error"}
            assert body["error"]["code"] == contract_errors.INVALID_REQUEST
            assert body["error"]["retryable"] is False
            assert body["error"]["message"]

        repeated = await _post_rule_test(_rule_test_payload(custom_without_content))
        assert repeated.status_code == 400
        assert repeated.json()["error"]["code"] == contract_errors.INVALID_REQUEST

        assert events == []
        assert events.llm_calls == []
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_request_domain_idempotency_replay_and_conflict(monkeypatch) -> None:
    """S1+S3：request 域幂等——显式键回放/冲突，无 request_id 时按正文摘要派生键且剔除录音地址。"""
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.modules.system.idempotency.model import SystemIdempotencyModel

    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {"status": "scored", "raw_score": 71, "reason": "显式首次", "evidence": []},
            {"status": "scored", "raw_score": 72, "reason": "派生首次", "evidence": []},
            {"status": "scored", "raw_score": 73, "reason": "换正文试跑", "evidence": []},
        ],
    )
    request_id = f"req-qc06-{uuid.uuid4().hex}"
    explicit_payload = _rule_test_payload(_custom_rule_config(content="显式请求键试跑"))
    explicit_payload["request_id"] = request_id
    conflict_payload = _rule_test_payload(_custom_rule_config(content="显式请求键换正文"))
    conflict_payload["request_id"] = request_id
    derived_payload = _rule_test_payload(_custom_rule_config(content="无请求键试跑"))
    volatile_payload = _rule_test_payload(_custom_rule_config(content="无请求键试跑"))
    volatile_recording = volatile_payload["input"]["recordings"][0]
    volatile_recording["url"] = "https://re-signed.example.com/a.mp3"
    volatile_recording["oss_url"] = "https://re-signed.example.com/a.mp3"
    changed_payload = _rule_test_payload(_custom_rule_config(content="无请求键换正文"))
    try:
        first_explicit = await _post_rule_test(explicit_payload)
        assert first_explicit.status_code == 200
        assert "x-idempotent-replay" not in first_explicit.headers
        assert first_explicit.json()["data"]["raw_score"] == 71.0
        assert len(events.llm_calls) == 1

        replay_explicit = await _post_rule_test(explicit_payload)
        assert replay_explicit.status_code == 200
        assert replay_explicit.headers.get("x-idempotent-replay") == "true"
        assert replay_explicit.json() == first_explicit.json()
        assert len(events.llm_calls) == 1

        conflict = await _post_rule_test(conflict_payload)
        assert conflict.status_code == 409
        conflict_body = conflict.json()
        assert conflict_body["error"]["code"] == contract_errors.IDEMPOTENCY_CONFLICT
        assert conflict_body["error"]["retryable"] is False
        assert conflict_body["error"]["message"]
        assert conflict_body.get("request_id") == request_id
        assert len(events.llm_calls) == 1

        first_derived = await _post_rule_test(derived_payload)
        assert first_derived.status_code == 200
        assert "x-idempotent-replay" not in first_derived.headers
        assert first_derived.json()["data"]["raw_score"] == 72.0
        assert len(events.llm_calls) == 2

        replay_derived = await _post_rule_test(derived_payload)
        assert replay_derived.status_code == 200
        assert replay_derived.headers.get("x-idempotent-replay") == "true"
        assert replay_derived.json() == first_derived.json()

        replay_volatile = await _post_rule_test(volatile_payload)
        assert replay_volatile.status_code == 200
        assert replay_volatile.headers.get("x-idempotent-replay") == "true"
        assert replay_volatile.json() == first_derived.json()
        assert len(events.llm_calls) == 2

        changed = await _post_rule_test(changed_payload)
        assert changed.status_code == 200
        assert "x-idempotent-replay" not in changed.headers
        assert changed.json()["data"]["raw_score"] == 73.0
        assert len(events.llm_calls) == 3

        async with async_session_factory() as session:
            stored = (
                await session.execute(
                    select(SystemIdempotencyModel).where(
                        SystemIdempotencyModel.scope == "request",
                        SystemIdempotencyModel.biz_id == request_id,
                    )
                )
            ).scalar_one_or_none()
        assert stored is not None
        assert stored.status == "succeeded"

        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID], request_id)


@requires_db
async def test_qc08_rule_test_syncs_recording_and_transcribes_before_judge(monkeypatch) -> None:
    """带 ready 录音且无转写：先同步下载并转写，转写注入判定材料，请求结束即删临时文件。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        transcript="座席已核实并恢复VPN连接",
        judgements=[
            {
                "status": "scored",
                "raw_score": 90,
                "reason": "通话确认问题解决",
                "evidence": [
                    {
                        "source_type": "audio",
                        "text": "座席确认恢复",
                        "time_label": "00:10-00:20",
                        "started_at_seconds": 10,
                        "ended_at_seconds": 20,
                        "transcript_text": "座席已核实并恢复VPN连接",
                    }
                ],
            }
        ],
    )
    temp_paths = _recording_download_spy(monkeypatch)
    payload = _rule_test_payload(_ai_rule_config(prompt="检查通话是否确认解决"))
    try:
        response = await _post_rule_test(payload)
        assert response.status_code == 200
        assert response.json()["data"]["status"] == "scored"
        assert response.json()["data"]["raw_score"] == 90.0
        audio_evidence = response.json()["data"]["evidence"][0]
        assert audio_evidence["audio_url"] == "https://storage.example.com/recording.mp3"
        assert audio_evidence["transcript_text"] == "座席已核实并恢复VPN连接"

        assert len(temp_paths) == 1
        assert not temp_paths[0].exists()
        assert len(events.asr_client.calls) == 1
        asr_call = events.asr_client.calls[0]
        assert asr_call["audio"] == temp_paths[0]
        assert asr_call["filename"] == "recording.mp3"
        assert asr_call["content_type"] == "audio/mpeg"

        llm_payload = json.loads(events.llm_calls[0]["messages"][1].content)
        assert llm_payload["materials"]["transcript"] == "座席已核实并恢复VPN连接"
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("url_expired", "AUDIO_URL_EXPIRED：录音地址已失效，需重新下发地址后再质检"),
        ("too_large", "AUDIO_TOO_LARGE：录音超过允许上限"),
        ("download_failed", "AUDIO_DOWNLOAD_FAILED：录音下载失败：来源服务暂时不可用"),
        ("asr_failed", "ASR_FAILED：录音转写失败：转写服务不可用"),
        ("transcript_empty", "TRANSCRIPT_EMPTY：转写文本为空，无法执行规则判定"),
        ("unexpected_error", "AUDIO_DOWNLOAD_FAILED：录音下载失败：来源服务暂时不可用"),
    ],
)
@requires_db
async def test_qc08_rule_test_projects_recording_failure(
    monkeypatch, case: str, expected_reason: str
) -> None:
    """下载/转写失败与空转写都投影四态 failed，reason 以「码值：文案」开头，临时文件即删且不写 voice 表。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    if case == "url_expired":
        temp_paths = _recording_download_spy(
            monkeypatch, error=DownloadError("expired", status_code=404)
        )
    elif case == "too_large":
        temp_paths = _recording_download_spy(
            monkeypatch, error=DownloadError("too large", too_large=True)
        )
    elif case == "download_failed":
        temp_paths = _recording_download_spy(monkeypatch, error=DownloadError("timeout"))
    elif case == "unexpected_error":
        temp_paths = _recording_download_spy(monkeypatch, error=RuntimeError("disk error"))
    elif case == "asr_failed":
        _stub_recording(monkeypatch, asr_error=RuntimeError("asr down"))
        temp_paths = _recording_download_spy(monkeypatch)
    else:
        _stub_recording(monkeypatch, transcript="   ")
        temp_paths = _recording_download_spy(monkeypatch)
    payload = _rule_test_payload(_ai_rule_config(prompt=f"失败投影-{case}"))
    try:
        response = await _post_rule_test(payload)
        assert response.status_code == 200
        assert response.json() == {
            "code": 200,
            "message": "success",
            "data": {"status": "failed", "reason": expected_reason, "evidence": []},
        }
        assert events.llm_calls == []
        assert len(temp_paths) == 1
        assert not temp_paths[0].exists()
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_rule_test_without_usable_recording_skips_download_and_asr(monkeypatch) -> None:
    """无录音或空录音态沿用既有口径：不下载不转写，直接按无转写判定并正常返回。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(
        monkeypatch,
        judgements=[
            {"status": "scored", "raw_score": 88, "reason": "无录音也完成判定", "evidence": []},
            {"status": "scored", "raw_score": 80, "reason": "失败态录音沿用无转写", "evidence": []},
            {"status": "scored", "raw_score": 82, "reason": "无录音态沿用无转写", "evidence": []},
        ],
    )
    temp_paths = _recording_download_spy(monkeypatch)
    failed_recording = _rule_test_recording()
    failed_recording["status"] = "failed"
    empty_recording = _rule_test_recording()
    empty_recording.update(
        {"status": "no_recording", "oss_url": None, "udesk_url": None, "url": None}
    )
    payloads = [
        _rule_test_payload(_ai_rule_config(prompt="无录音列表"), recordings=[]),
        _rule_test_payload(_ai_rule_config(prompt="录音失败态"), recordings=[failed_recording]),
        _rule_test_payload(_ai_rule_config(prompt="无录音态"), recordings=[empty_recording]),
    ]
    try:
        for payload in payloads:
            response = await _post_rule_test(payload)
            assert response.status_code == 200
            assert response.json()["data"]["status"] == "scored"
        assert temp_paths == []
        assert events.asr_client.calls == []
        assert len(events.llm_calls) == 3
        transcripts = [
            json.loads(record["messages"][1].content)["materials"]["transcript"]
            for record in events.llm_calls
        ]
        assert transcripts == ["", "", ""]
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc08_rule_test_ready_recording_without_url_fails_url_expired(monkeypatch) -> None:
    """录音态 ready 但地址为空：不得编造转写，投影 failed 并以 AUDIO_URL_EXPIRED 开头。"""
    outbound = _stub_gsi_contract(monkeypatch)
    events = _stub_qc_scene(monkeypatch)
    temp_paths = _recording_download_spy(monkeypatch)
    recording = _rule_test_recording()
    recording.update({"oss_url": None, "udesk_url": None, "url": None})
    payload = _rule_test_payload(_ai_rule_config(prompt="录音地址为空"), recordings=[recording])
    try:
        response = await _post_rule_test(payload)
        assert response.status_code == 200
        assert response.json() == {
            "code": 200,
            "message": "success",
            "data": {
                "status": "failed",
                "reason": "AUDIO_URL_EXPIRED：录音地址已失效，需重新下发地址后再质检",
                "evidence": [],
            },
        }
        assert temp_paths == []
        assert events.llm_calls == []
        assert _rows_are_empty(await _fetch_qc_rows(QC06_JOB_ID))
        assert outbound == []
    finally:
        await _cleanup_rule_test_idempotency()
        await _cleanup_qc_jobs([QC06_JOB_ID])


@requires_db
async def test_qc04_recording_download_failure_fails_job_with_contract_code(monkeypatch) -> None:
    """录音下载映射为地址失效：第一步失败即止，任务落 AUDIO_URL_EXPIRED，只发 accepted/running/failed 回调。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    _stub_recording(monkeypatch, download_error=DownloadError("expired", status_code=404))
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "failed"
        assert job.error_code == "AUDIO_URL_EXPIRED"
        assert job.error_message == "录音地址已失效，需重新下发地址后再质检"
        assert job.finished_time is not None
        assert job.transcript is None
        steps = rows["steps"]
        assert [step.step for step in steps] == [VOICE_QC_STEPS[0]]
        assert steps[0].status == "failed"
        assert steps[0].error_code == "AUDIO_URL_EXPIRED"
        assert steps[0].error_message == "录音地址已失效，需重新下发地址后再质检"
        assert steps[0].finished_time is not None
        assert rows["result"] is None
        assert rows["report"] is None
        assert _catalog_requests(outbound) == []
        assert _callback_requests(outbound, status="succeeded", job_id=job_id) == []
        failed = _callback_requests(outbound, status="failed", job_id=job_id)
        assert len(failed) == 1
        assert failed[0]["body"]["error_code"] == "AUDIO_URL_EXPIRED"
        assert failed[0]["body"]["error_message"] == "录音地址已失效，需重新下发地址后再质检"
        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("failed", "succeeded", 3),
        ]
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_asr_failure_fails_job_with_asr_failed(monkeypatch) -> None:
    """ASR 调用失败：第一步落录音投影，第二步失败即止并落 ASR_FAILED，不产结果与报告。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    _stub_recording(monkeypatch, asr_error=RuntimeError("asr down"))
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "failed"
        assert job.error_code == "ASR_FAILED"
        assert job.error_message == "录音转写失败：转写服务不可用"
        assert job.finished_time is not None
        assert job.transcript is None
        steps = rows["steps"]
        assert [step.step for step in steps] == list(VOICE_QC_STEPS[:2])
        assert steps[0].status == "succeeded"
        assert steps[0].output == {
            "call_id": "call-demo",
            "format": "mp3",
            "duration_sec": 60,
            "size_bytes": len(FIXTURE_MP3_BYTES),
            "storage_type": "obs",
        }
        assert steps[1].status == "failed"
        assert steps[1].error_code == "ASR_FAILED"
        assert steps[1].error_message == "录音转写失败：转写服务不可用"
        assert steps[1].finished_time is not None
        assert rows["result"] is None
        assert rows["report"] is None
        assert _catalog_requests(outbound) == []
        failed = _callback_requests(outbound, status="failed", job_id=job_id)
        assert len(failed) == 1
        assert failed[0]["body"]["error_code"] == "ASR_FAILED"
        assert failed[0]["body"]["error_message"] == "录音转写失败：转写服务不可用"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_empty_transcript_fails_job_with_transcript_empty(monkeypatch) -> None:
    """ASR 返回空白文本：转写去空白后为空按 TRANSCRIPT_EMPTY 失败并落对应文案。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch, transcript="   ")
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "failed"
        assert job.error_code == "TRANSCRIPT_EMPTY"
        assert job.error_message == "转写文本为空，无法执行规则判定"
        assert job.transcript is None
        steps = rows["steps"]
        assert [step.step for step in steps] == list(VOICE_QC_STEPS[:2])
        assert [step.status for step in steps] == ["succeeded", "failed"]
        assert steps[1].error_code == "TRANSCRIPT_EMPTY"
        assert steps[1].error_message == "转写文本为空，无法执行规则判定"
        assert rows["result"] is None
        assert rows["report"] is None
        assert _catalog_requests(outbound) == []
        failed = _callback_requests(outbound, status="failed", job_id=job_id)
        assert len(failed) == 1
        assert failed[0]["body"]["error_code"] == "TRANSCRIPT_EMPTY"
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_existing_transcript_skips_download_and_asr(monkeypatch) -> None:
    """任务已有转写文本：跳过录音拉取（不下载）与 ASR 调用，后续步骤照常完成并成功收尾。"""
    outbound = _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    asr_client = _FakeAsrClient(transcript="不应被调用")

    async def _forbidden_download(*args: Any, **kwargs: Any) -> DownloadInfo:
        """已有转写文本时任何下载调用都直接失败。"""
        raise AssertionError("已有转写文本不应下载录音")

    monkeypatch.setattr(recording_module, "download_to_file", _forbidden_download)
    monkeypatch.setattr(recording_module, "get_asr_client", lambda: asr_client)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        await _preset_qc_job(job_id, transcript="已有转写内容")
        await _trigger_qc_startup_recovery()

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        assert job.transcript == "已有转写内容"
        assert job.error_code is None and job.error_message is None
        steps = rows["steps"]
        assert [step.step for step in steps] == list(VOICE_QC_STEPS)
        assert [step.status for step in steps] == ["skipped", "succeeded"] + ["succeeded"] * 6
        assert steps[0].error_code is None
        assert steps[1].output == {"transcript_chars": len("已有转写内容")}
        assert asr_client.calls == []
        assert rows["result"] is not None
        assert rows["report"] is not None
        assert len(_catalog_requests(outbound)) == 1
        assert len(_callback_requests(outbound, status="succeeded", job_id=job_id)) == 1
    finally:
        await _cleanup_qc_jobs([job_id])


@requires_db
async def test_qc04_resume_without_transcript_redownloads_and_transcribes(monkeypatch) -> None:
    """上一轮已完成录音拉取但没留下转写文本：续跑从第一步重下录音并重新转写（临时文件不跨轮次）。"""
    from app.core.database import async_session_factory
    from app.modules.voice.qc_step.model import VoiceQcStepModel

    _stub_gsi_contract(monkeypatch)
    _stub_qc_scene(monkeypatch)
    asr_client = _stub_recording(monkeypatch)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        await _preset_qc_job(job_id, status="running", attempt=1, transcript=None)
        async with async_session_factory() as session, session.begin():
            session.add(
                VoiceQcStepModel(
                    job_id=job_id,
                    attempt=1,
                    step=VOICE_QC_STEPS[0],
                    seq=1,
                    status="succeeded",
                    output={"call_id": "call-demo", "format": "mp3"},
                    started_time=datetime.now(UTC),
                    finished_time=datetime.now(UTC),
                )
            )

        await _trigger_qc_startup_recovery()

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job.status == "succeeded"
        assert job.attempt == 2
        assert job.transcript == DEFAULT_TRANSCRIPT
        assert job.error_code is None and job.error_message is None
        old_steps = [step for step in rows["steps"] if step.attempt == 1]
        new_steps = [step for step in rows["steps"] if step.attempt == 2]
        assert [step.step for step in old_steps] == [VOICE_QC_STEPS[0]]
        assert [step.step for step in new_steps] == list(VOICE_QC_STEPS)
        assert all(step.status == "succeeded" for step in new_steps)
        assert new_steps[0].output["format"] == "mp3"
        assert new_steps[0].output["size_bytes"] == len(FIXTURE_MP3_BYTES)
        assert new_steps[1].output == {
            "transcript_chars": len(DEFAULT_TRANSCRIPT),
            "source": "asr",
        }
        assert len(asr_client.calls) == 1
        assert asr_client.calls[0]["filename"] == "recording.mp3"
        assert asr_client.calls[0]["content_type"] == "audio/mpeg"
        assert rows["result"] is not None
        assert rows["report"] is not None
    finally:
        await _cleanup_qc_jobs([job_id])


async def _slow_summary(messages: list[Any]) -> Any:
    """慢摘要替身：模拟模型超时（配合把用途预算压到毫秒级）。"""
    await asyncio.sleep(0.05)
    return copy.deepcopy(DEFAULT_REPORT_SUMMARY_DRAFT)


@requires_db
async def test_qc_report_summary_pipeline_fills_model_summary_into_report(monkeypatch) -> None:
    """票 06：报告摘要场景一次结构化调用填充整单摘要、建议、逐单摘要、风险与工单一致性。"""
    outbound = _stub_gsi_contract(monkeypatch)
    draft = {
        "ai_summary": "用户反馈 VPN 无法连接，座席重建会话后恢复，用户确认可正常访问内网。",
        "improvement_advice": "建议回访确认连续 3 天连接正常。",
        "related_tickets": [
            {"number": "INC-DEMO-001", "ai_summary": "VPN 会话异常，重建会话后恢复。"},
            {"number": "INC-NOT-EXIST", "ai_summary": "不存在的单号应被丢弃。"},
        ],
        "risks": [
            {"name": "未记录复发情况", "type": "记录规范", "level": "medium"},
            {"name": "", "type": "", "level": "low"},
        ],
        "ticket_consistency": {"status": "consistent", "summary": "工单记录与通话过程一致"},
        "consistency_checks": [
            {
                "id": "check-ticket",
                "name": "解决方案一致性",
                "score": 98.5,
                "result": "一致",
                "remark": "解决方案与通话一致",
                "scope": "ticket",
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
    events = _stub_qc_scene(monkeypatch, summaries=[draft])
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        report = rows["report"]
        assert report is not None
        payload = report.payload

        assert payload["summary"]["ai_summary"] == draft["ai_summary"]
        assert payload["improvement_advice"] == draft["improvement_advice"]
        assert len(payload["related_tickets"]) == 1
        assert payload["related_tickets"][0]["number"] == "INC-DEMO-001"
        assert payload["related_tickets"][0]["ai_summary"] == draft["related_tickets"][0]["ai_summary"]

        scoring = payload["scoring"]
        assert scoring["knowledge_consistency"] == {
            "status": "insufficient",
            "summary": "未接入授权知识检索，无法核对知识一致性",
        }
        assert scoring["ticket_consistency"] == draft["ticket_consistency"]
        assert scoring["risks"] == [
            {"name": "未记录复发情况", "type": "记录规范", "level": "medium"}
        ]
        assert payload["consistency_checks"] == [
            {
                "id": "check-ticket",
                "name": "解决方案一致性",
                "score": 98.5,
                "result": "一致",
                "remark": "解决方案与通话一致",
                "scope": "ticket",
                "source": "ai",
            }
        ]
        assert all(item["scope"] == "ticket" for item in payload["consistency_checks"])

        result = rows["result"]
        assert result is not None
        assert result.summary["ai_summary"] == draft["ai_summary"]

        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]
        assert len(_callback_requests(outbound)) == 3
        terminal = _callback_requests(outbound, status="succeeded")
        assert len(terminal) == 1
        assert terminal[0]["body"]["result"] == payload

        assert len(events.summary_calls) == 1
        assert events.summary_calls[0]["schema"] is report_summary_module.ReportSummaryDraft
        assert events.summary_calls[0]["messages"][0].content == "报告摘要骨架"
    finally:
        await _cleanup_qc_jobs([job_id])


@pytest.mark.parametrize(
    "case",
    [
        "scene_unavailable",
        "render_error",
        "model_error",
        "timeout",
        "invalid_shape",
        "blank_summary",
    ],
)
@requires_db
async def test_qc_report_summary_pipeline_degrades_to_deterministic_template(
    monkeypatch, case: str
) -> None:
    """票 06：摘要场景/模型/结构任一失败都降级确定性模板，任务照常成功并回调。"""
    outbound = _stub_gsi_contract(monkeypatch)
    stub_kwargs: dict[str, Any] = {
        "judgements": [
            {"status": "scored", "raw_score": 0, "reason": "工作记录缺少处理步骤", "evidence": []},
            {"status": "missing", "reason": "缺少通话转写依据", "evidence": []},
        ]
    }
    if case == "scene_unavailable":
        stub_kwargs["summary_scene_error"] = RuntimeError("summary scene missing")
    elif case == "render_error":
        stub_kwargs["summary_render_error"] = RuntimeError("summary render broken")
    elif case == "model_error":
        stub_kwargs["summaries"] = [RuntimeError("summary model down")]
    elif case == "timeout":
        stub_kwargs["summaries"] = [_slow_summary]
    elif case == "invalid_shape":
        stub_kwargs["summaries"] = [{"ai_summary": "缺少必填字段的草稿"}]
    else:
        stub_kwargs["summaries"] = [{**DEFAULT_REPORT_SUMMARY_DRAFT, "ai_summary": "   "}]
    events = _stub_qc_scene(monkeypatch, **stub_kwargs)
    if case == "timeout":
        monkeypatch.setattr(report_summary_module, "purpose_timeout", lambda purpose: 0.001)
    job_id = f"qc-{uuid.uuid4().hex[:12]}"
    try:
        response = await _post_qc(_body(_qc_batch_payload(job_id)))
        assert response.status_code == 200
        assert response.json()["data"] == {"accepted": 1, "rejected": []}

        rows = await _fetch_qc_rows(job_id)
        job = rows["job"]
        assert job is not None and job.status == "succeeded"
        assert job.error_code is None
        report = rows["report"]
        assert report is not None
        payload = report.payload

        summary = payload["summary"]
        assert summary["ai_summary"].strip()
        assert "本通质检" in summary["ai_summary"]
        advice = payload["improvement_advice"]
        assert "未通过规则" in advice and "自主规则示例" in advice
        assert "缺少依据规则" in advice and "AI自定义规则示例" in advice
        assert payload["related_tickets"][0]["ai_summary"] == "VPN连接异常"

        scoring = payload["scoring"]
        assert scoring["knowledge_consistency"] == {
            "status": "insufficient",
            "summary": "未接入授权知识检索，无法核对知识一致性",
        }
        assert scoring["ticket_consistency"] == {
            "status": "insufficient",
            "summary": "模型摘要不可用，未生成工单一致性分析",
        }
        assert scoring["risks"] == []
        assert payload["consistency_checks"] == []

        result = rows["result"]
        assert result is not None
        assert result.summary["ai_summary"] == summary["ai_summary"]

        assert _ledger_kinds(rows) == [
            ("accepted", "succeeded", 1),
            ("running", "succeeded", 2),
            ("succeeded", "succeeded", 3),
        ]
        terminal = _callback_requests(outbound, status="succeeded")
        assert len(terminal) == 1
        assert terminal[0]["body"]["result"] == payload
        if case in ("scene_unavailable", "render_error"):
            assert events.summary_calls == []
        else:
            assert len(events.summary_calls) == 1
    finally:
        await _cleanup_qc_jobs([job_id])


def test_qc_step_failure_sanitizes_custom_and_unexpected_errors() -> None:
    """步骤失败对外只给该步兜底文案：基座 5xx 与未知异常都不透出内部细节。"""
    custom = runner_module._failure_of(
        CustomException(
            msg="场景 qc-rule-judge 未登记：请检查 sbp_ai_system_agent_config",
            status_code=503,
        ),
        "judge_rules",
    )
    unexpected = runner_module._failure_of(
        RuntimeError("upstream http://10.0.0.8:9000 failed"), "judge_rules"
    )

    assert custom == ("LLM_FAILED", "规则执行失败：模型服务不可用")
    assert unexpected == custom
