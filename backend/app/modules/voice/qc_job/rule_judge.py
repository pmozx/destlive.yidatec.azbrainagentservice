"""规则级三态判定（fixed 纯代码求值 / custom、ai 各一次结构化模型调用）。

三条边界：

1. **非图单次调用**：模板发布版与模型档案来自登记场景 ``qc-rule-judge``（ADR-0008 /
   ADR-0014），本模块不装配图、不直接构造图，也不回落任何代码内骨架；
2. **三态口径**：``scored`` 带数值；``missing`` 记 0 分入分母并注明缺失字段；
   ``not_applicable`` 数值字段显式 null、evidence 为空、由 reason 说明；技术失败抛
   ``RuleJudgeError`` 让整单失败，不包装成规则级状态（GLOSSARY「规则级状态」）；
3. **格式与安全边界只在模板发布版**：判定标准、语言与无证据口径都来自调用方传入的
   渲染后模板正文，本模块只组装规则与业务材料，不写第二份。
"""

import asyncio
import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.agents import SceneAssets
from app.core.agents.profiles import purpose_timeout
from app.core.clients import get_llm_client
from app.core.logger import logger
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot

#: 规则判定技术失败的 v3 码值与固定对外文案（错误码映射_v0.3.json）
RULE_JUDGE_FAILED_CODE = "LLM_FAILED"
RULE_JUDGE_FAILED_MESSAGE = "规则执行失败：模型服务不可用"

RULE_STATUS_SCORED = "scored"
RULE_STATUS_MISSING = "missing"
RULE_STATUS_NOT_APPLICABLE = "not_applicable"

RULE_NOT_APPLICABLE_REASON = "本次业务场景不涉及此规则"
RULE_MISSING_DEFAULT_REASON = "缺少必要业务依据，按 0 分计入分母"
RULE_SCORED_DEFAULT_REASON = "规则判定完成"
FIXED_RULE_PASS_REASON = "固定规则校验通过"
FIXED_RULE_FAIL_REASON = "固定规则未通过校验"

DEFAULT_PASS_SCORE = 70.0

#: 字段路径解析不到时的哨兵（与「值为 None」区分，便于组装材料时回落 null）
_MISSING = object()


class RuleJudgeError(Exception):
    """规则判定技术失败：携带任务级失败码与固定对外中文说明。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RuleJudgement(BaseModel):
    """单条规则的模型结构化判定结果（三态与分值口径由模板发布版约束）。"""

    status: Literal["scored", "missing", "not_applicable"]
    raw_score: float | None = None
    reason: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)


def _round2(value: float) -> float:
    """两位小数四舍五入（Decimal ROUND_HALF_UP，避免二进制浮点舍入漂移）。"""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _as_number(value: Any, fallback: float | None) -> float | None:
    """取数值（拒绝 bool）；缺失或非数值回落给定默认。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return float(value)


def _max_score(rule: dict[str, Any]) -> float:
    """规则满分：缺省按 100 分计（冻结规则字段必填，兜底只为异常快照不炸）。"""
    value = _as_number(rule.get("max_score"), None)
    return value if value is not None else 100.0


def _primary_ticket(job: VoiceQcJobSnapshot) -> dict[str, Any] | None:
    """取主子单：优先 is_primary=True，否则首条；无子单返回 None。"""
    tickets = job.tickets or []
    if not tickets:
        return None
    for ticket in tickets:
        if isinstance(ticket, dict) and ticket.get("is_primary") is True:
            return ticket
    return tickets[0] if isinstance(tickets[0], dict) else None


def _lookup_path(root: Any, parts: list[str]) -> Any:
    """按点路径在 dict / list 里逐层取值；路径不存在返回哨兵。"""
    current = root
    for part in parts:
        if isinstance(current, dict):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, list):
            try:
                index = int(part)
            except (TypeError, ValueError):
                return _MISSING
            if index < 0 or index >= len(current):
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


def _detail_objects(container: dict[str, Any]) -> list[dict[str, Any]]:
    """取记录上的详情容器：01 形状是 detail 单对象，06 形状是 details 数组。"""
    details: list[dict[str, Any]] = []
    detail = container.get("detail")
    if isinstance(detail, dict):
        details.append(detail)
    detail_list = container.get("details")
    if isinstance(detail_list, list):
        details.extend(item for item in detail_list if isinstance(item, dict))
    return details


def _resolve_field(job: VoiceQcJobSnapshot, field: str) -> Any:
    """在任务快照里解析规则字段路径（支持 interaction. / detail. / details. / ticket. 前缀）。

    通用路径按「主子单 → 主子单详情 → interaction → 其他子单 → 其他子单详情 → recording」
    顺序找第一个命中的容器；找不到返回哨兵，由调用方按「字段缺失」处理。
    """
    text = str(field or "").strip()
    parts = [part for part in text.split(".") if part != ""]
    if not parts:
        return _MISSING
    primary = _primary_ticket(job)
    interaction = job.interaction or {}
    if job.recording:
        recording: dict[str, Any] = job.recording
    else:
        recording = {}
    head = parts[0]
    if head == "interaction":
        return _lookup_path(interaction, parts[1:])
    if head == "recording":
        return _lookup_path(recording, parts[1:])
    if head in ("detail", "details"):
        if primary is not None:
            detail_list = primary.get("details")
            if isinstance(detail_list, list):
                found = _lookup_path(detail_list, parts[1:])
                if found is not _MISSING:
                    return found
            for detail in _detail_objects(primary):
                found = _lookup_path(detail, parts[1:])
                if found is not _MISSING:
                    return found
        return _lookup_path(interaction, parts[1:])
    if head == "ticket":
        return _lookup_path(primary or {}, parts[1:])
    if head == "transcript":
        return job.transcript if len(parts) == 1 else _MISSING

    candidates: list[Any] = []
    if primary is not None:
        candidates.append(primary)
        candidates.extend(_detail_objects(primary))
    candidates.append(interaction)
    for ticket in job.tickets or []:
        if not isinstance(ticket, dict):
            continue
        candidates.append(ticket)
        candidates.extend(_detail_objects(ticket))
    if recording:
        candidates.append(recording)
    for root in candidates:
        found = _lookup_path(root, parts)
        if found is not _MISSING:
            return found
    return _MISSING


def _is_empty_value(value: Any) -> bool:
    """字段视为缺失：路径不存在、None 或空字符串（含纯空白）。"""
    if value is _MISSING or value is None:
        return True
    return isinstance(value, str) and value.strip() == ""


def _applicable_scenarios(job: VoiceQcJobSnapshot) -> set[str]:
    """本通适用场景集合：有子单取 tickets[].ticket_type 并集；无子单取 interaction.contact_type。"""
    if job.tickets:
        values: set[str] = set()
        for ticket in job.tickets:
            if not isinstance(ticket, dict):
                continue
            value = str(ticket.get("ticket_type") or "").strip()
            if value:
                values.add(value)
        return values
    interaction = job.interaction or {}
    value = str(interaction.get("contact_type") or "").strip()
    return {value} if value else set()


def _scenario_not_applicable(rule: dict[str, Any], applicable: set[str]) -> bool:
    """规则声明了 scenarios 且与本通场景无交集时判不适用；scenarios 为空不限制。"""
    raw = rule.get("scenarios")
    if not isinstance(raw, list):
        return False
    scenarios = {str(item).strip() for item in raw if str(item or "").strip()}
    if not scenarios:
        return False
    return not (scenarios & applicable)


def _fold(items: list[tuple[bool, str]]) -> bool:
    """按数组顺序左折叠：第 i 项的 logic 连接第 i 项与第 i+1 项，未知逻辑按 AND。"""
    if not items:
        return True
    result = items[0][0]
    for index in range(1, len(items)):
        connector = items[index - 1][1].strip().upper()
        value = items[index][0]
        result = (result or value) if connector == "OR" else (result and value)
    return result


def _evaluate_row(job: VoiceQcJobSnapshot, row: dict[str, Any]) -> bool:
    """fixed 单行判定（eq / contains / not_contains；区分大小写且不去空格）。"""
    field = str(row.get("field") or "")
    actual = _resolve_field(job, field)
    actual_text = "" if actual is _MISSING or actual is None else str(actual)
    judge = str(row.get("judge") or "").strip().lower()
    expected = row.get("value")
    expected_text = "" if expected is None else str(expected)
    if judge == "eq":
        return actual_text == expected_text
    if judge == "contains":
        return expected_text in actual_text
    if judge == "not_contains":
        return expected_text not in actual_text
    logger.warning("fixed 规则出现未知判定方式：rule_id={} judge={}", row.get("rule_id"), judge)
    return False


def _evaluate_fixed(job: VoiceQcJobSnapshot, rule: dict[str, Any]) -> tuple[str, float, str]:
    """fixed 规则纯代码求值，返回（状态, 标准分, 理由）。

    任一行的字段缺失或包含类对照值为空都返回 ``missing``（备注缺失字段，不按真假短路）；
    空 ``groups`` 视为无可对照条件、按通过给满分（兼容弱配置快照）。
    """
    config = rule.get("config")
    config = config if isinstance(config, dict) else {}
    groups = config.get("groups")
    if not isinstance(groups, list) or not groups:
        return RULE_STATUS_SCORED, 100.0, FIXED_RULE_PASS_REASON

    missing_fields: list[str] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        for row in group.get("rows") or []:
            if not isinstance(row, dict):
                continue
            field = str(row.get("field") or "")
            actual = _resolve_field(job, field)
            judge = str(row.get("judge") or "").strip().lower()
            expected = row.get("value")
            compare_empty = judge in ("contains", "not_contains") and (
                expected is None or str(expected) == ""
            )
            if (_is_empty_value(actual) or compare_empty) and field not in missing_fields:
                missing_fields.append(field or "(未配置字段)")
    if missing_fields:
        return RULE_STATUS_MISSING, 0.0, f"缺少判定字段：{'、'.join(missing_fields)}"

    group_items: list[tuple[bool, str]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        rows = [row for row in (group.get("rows") or []) if isinstance(row, dict)]
        row_items = [
            (_evaluate_row(job, row), str(row.get("logic") or "AND")) for row in rows
        ]
        group_items.append((_fold(row_items), str(group.get("logic") or "AND")))
    passed = _fold(group_items)
    if passed:
        return RULE_STATUS_SCORED, 100.0, FIXED_RULE_PASS_REASON
    return RULE_STATUS_SCORED, 0.0, FIXED_RULE_FAIL_REASON


def _pass_threshold(
    rule: dict[str, Any], rule_snapshot: dict[str, Any] | None, category_id: str
) -> float:
    """规则通过线：规则配置 thresholds.pass → 冻结分类 pass_score → 全局阈值 → 70。"""
    config = rule.get("config")
    if isinstance(config, dict):
        thresholds = config.get("thresholds")
        if isinstance(thresholds, dict):
            value = _as_number(thresholds.get("pass"), None)
            if value is not None:
                return value
    if isinstance(rule_snapshot, dict):
        for category in rule_snapshot.get("categories") or []:
            if not isinstance(category, dict):
                continue
            if str(category.get("category_id") or "") == category_id:
                value = _as_number(category.get("pass_score"), None)
                if value is not None:
                    return value
        thresholds = rule_snapshot.get("thresholds")
        if isinstance(thresholds, dict):
            value = _as_number(thresholds.get("pass"), None)
            if value is not None:
                return value
    return DEFAULT_PASS_SCORE


def _llm_payload(job: VoiceQcJobSnapshot, rule: dict[str, Any]) -> dict[str, Any]:
    """组装 custom / ai 规则的模型输入：规则口径 + 按 dataScope / path 截取的业务材料。"""
    kind = str(rule.get("kind") or "").strip().lower()
    config = rule.get("config")
    config = config if isinstance(config, dict) else {}
    rule_payload: dict[str, Any] = {
        "rule_id": str(rule.get("rule_id") or ""),
        "name": str(rule.get("name") or ""),
        "kind": kind,
        "max_score": _max_score(rule),
    }
    materials: dict[str, Any] = {}
    if kind == "custom":
        path = config.get("path")
        path = path if isinstance(path, dict) else {}
        fields = path.get("field")
        if isinstance(fields, str):
            fields = [fields]
        field_values: dict[str, Any] = {}
        for item in fields if isinstance(fields, list) else []:
            field_name = str(item)
            value = _resolve_field(job, field_name)
            field_values[field_name] = None if value is _MISSING else value
        rule_payload["path"] = {
            "channel": str(path.get("channel") or ""),
            "target": str(path.get("target") or ""),
        }
        rule_payload["content"] = str(config.get("content") or "")
        materials["fields"] = field_values
        return {"rule": rule_payload, "materials": materials}

    scope = config.get("dataScope")
    scopes = [str(item) for item in scope] if isinstance(scope, list) else []
    rule_payload["dataScope"] = scopes
    rule_payload["prompt"] = str(config.get("prompt") or "")

    def _scope_has(tokens: tuple[str, ...]) -> bool:
        return any(any(token in item.lower() for token in tokens) for item in scopes)

    if _scope_has(("工单", "ticket")):
        materials["interaction"] = job.interaction or {}
        materials["tickets"] = job.tickets or []
    if _scope_has(("转录", "转写", "transcript", "通话")):
        materials["transcript"] = job.transcript or ""
    if _scope_has(("录音", "audio", "音频")):
        recording = job.recording or {}
        materials["recording"] = {
            key: recording.get(key)
            for key in ("call_id", "url", "duration_sec", "format")
            if key in recording
        }
    return {"rule": rule_payload, "materials": materials}


async def _evaluate_llm(
    job: VoiceQcJobSnapshot,
    rule: dict[str, Any],
    assets: SceneAssets,
    system_prompt: str,
) -> RuleJudgement:
    """单条规则一次结构化模型调用；任何调用或结构异常都映射成 ``RuleJudgeError``。"""
    payload = _llm_payload(job, rule)
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=json.dumps(payload, ensure_ascii=False)),
    ]
    rule_id = str(rule.get("rule_id") or "")
    try:
        model = get_llm_client().chat_model(assets.profile).with_structured_output(RuleJudgement)
        timeout = purpose_timeout(assets.profile.purpose)
        if timeout:
            verdict = await asyncio.wait_for(model.ainvoke(messages), timeout)
        else:
            verdict = await model.ainvoke(messages)
    except Exception as exc:  # noqa: BLE001 技术失败必须升级为整单失败，不包装成 missing
        logger.warning(
            "规则判定模型调用失败：job_id={} rule_id={} error={}",
            job.job_id,
            rule_id,
            exc,
        )
        raise RuleJudgeError(RULE_JUDGE_FAILED_CODE, RULE_JUDGE_FAILED_MESSAGE) from exc
    if not isinstance(verdict, RuleJudgement):
        try:
            verdict = RuleJudgement(**dict(verdict))
        except Exception as exc:  # noqa: BLE001 同上
            logger.warning(
                "规则判定返回结构不可解析：job_id={} rule_id={} error={}",
                job.job_id,
                rule_id,
                exc,
            )
            raise RuleJudgeError(RULE_JUDGE_FAILED_CODE, RULE_JUDGE_FAILED_MESSAGE) from exc
    if verdict.status == RULE_STATUS_SCORED:
        raw = verdict.raw_score
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            logger.warning(
                "规则判定 scored 缺少有效数值：job_id={} rule_id={} raw_score={!r}",
                job.job_id,
                rule_id,
                raw,
            )
            raise RuleJudgeError(RULE_JUDGE_FAILED_CODE, RULE_JUDGE_FAILED_MESSAGE)
        if not (0.0 <= float(raw) <= 100.0):
            logger.warning(
                "规则判定 scored 分值越界：job_id={} rule_id={} raw_score={!r}",
                job.job_id,
                rule_id,
                raw,
            )
            raise RuleJudgeError(RULE_JUDGE_FAILED_CODE, RULE_JUDGE_FAILED_MESSAGE)
    return verdict


def _evidence_number(value: Any) -> int | float:
    """证据时间字段只接受数值（拒绝 bool），缺失记 0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value


def _normalize_evidence(items: Any, job: VoiceQcJobSnapshot) -> list[dict[str, Any]]:
    """把模型证据收敛成契约形状：只保留 audio / ticket_field，knowledge 等其他类型丢弃。"""
    if not isinstance(items, list):
        return []
    recording = job.recording or {}
    default_audio_url = str(recording.get("url") or "")
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        source_type = str(item.get("source_type") or "").strip()
        if source_type == "ticket_field":
            normalized.append(
                {
                    "source_type": "ticket_field",
                    "text": str(item.get("text") or ""),
                    "field_name": str(item.get("field_name") or ""),
                    "field_value": str(item.get("field_value") or ""),
                }
            )
        elif source_type == "audio":
            normalized.append(
                {
                    "source_type": "audio",
                    "text": str(item.get("text") or ""),
                    "time_label": str(item.get("time_label") or ""),
                    "started_at_seconds": _evidence_number(item.get("started_at_seconds")),
                    "ended_at_seconds": _evidence_number(item.get("ended_at_seconds")),
                    "audio_url": str(item.get("audio_url") or default_audio_url),
                    "transcript_text": str(item.get("transcript_text") or ""),
                }
            )
    return normalized


def _build_result(
    rule: dict[str, Any],
    *,
    status: str,
    raw_score: float | None,
    reason: str,
    evidence: list[dict[str, Any]],
    pass_threshold: float,
) -> dict[str, Any]:
    """把三态判定投影成 RuleResult 形状（not_applicable 数值字段显式 null）。"""
    base: dict[str, Any] = {
        "rule_id": str(rule.get("rule_id") or ""),
        "version_no": str(rule.get("version_no") or "V1.0"),
        "category_id": str(rule.get("category_id") or ""),
    }
    max_score = _max_score(rule)
    if status == RULE_STATUS_NOT_APPLICABLE:
        return {
            **base,
            "raw_score": None,
            "awarded_score": None,
            "deduction": None,
            "passed": None,
            "reason": reason or RULE_NOT_APPLICABLE_REASON,
            "evidence": [],
            "status": RULE_STATUS_NOT_APPLICABLE,
        }
    if status == RULE_STATUS_MISSING:
        return {
            **base,
            "raw_score": 0.0,
            "awarded_score": 0.0,
            "deduction": _round2(max_score),
            "passed": False,
            "reason": reason or RULE_MISSING_DEFAULT_REASON,
            "evidence": [],
            "status": RULE_STATUS_MISSING,
        }
    raw = _round2(float(raw_score or 0.0))
    awarded = _round2(raw * max_score / 100)
    return {
        **base,
        "raw_score": raw,
        "awarded_score": awarded,
        "deduction": _round2(max_score - awarded),
        "passed": raw >= pass_threshold,
        "reason": reason or RULE_SCORED_DEFAULT_REASON,
        "evidence": evidence,
        "status": RULE_STATUS_SCORED,
    }


async def judge_rules(
    job: VoiceQcJobSnapshot,
    rules: list[dict[str, Any]],
    assets: SceneAssets,
    system_prompt: str,
    *,
    rule_snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """逐条判定冻结规则并输出三态规则结果；规则级技术失败抛 ``RuleJudgeError``。

    Args:
        job: 任务只读快照，取 tickets / interaction / transcript / recording 作为业务材料。
        rules: 冻结快照里的平铺规则；按 rule_id 去重后保序执行，一规则只跑一次。
        assets: ``qc-rule-judge`` 场景资产，模型调用用其模型档案。
        system_prompt: 已按本轮 language 渲染的模板发布版正文，原样作系统消息。
        rule_snapshot: 冻结快照本体，用于取分类合格线与全局阈值；为空按默认 70 分。

    Returns:
        list[dict[str, Any]]: 与去重后规则一一对应的三态结果。
    """
    applicable = _applicable_scenarios(job)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("rule_id") or "")
        if rule_id in seen:
            continue
        seen.add(rule_id)
        category_id = str(rule.get("category_id") or "")
        threshold = _pass_threshold(rule, rule_snapshot, category_id)
        if _scenario_not_applicable(rule, applicable):
            results.append(
                _build_result(
                    rule,
                    status=RULE_STATUS_NOT_APPLICABLE,
                    raw_score=None,
                    reason=RULE_NOT_APPLICABLE_REASON,
                    evidence=[],
                    pass_threshold=threshold,
                )
            )
            continue
        kind = str(rule.get("kind") or "").strip().lower()
        if kind == "fixed":
            status, raw_score, reason = _evaluate_fixed(job, rule)
            results.append(
                _build_result(
                    rule,
                    status=status,
                    raw_score=raw_score,
                    reason=reason,
                    evidence=[],
                    pass_threshold=threshold,
                )
            )
            continue
        verdict = await _evaluate_llm(job, rule, assets, system_prompt)
        if verdict.status == RULE_STATUS_SCORED:
            results.append(
                _build_result(
                    rule,
                    status=RULE_STATUS_SCORED,
                    raw_score=float(verdict.raw_score or 0.0),
                    reason=verdict.reason.strip() or RULE_SCORED_DEFAULT_REASON,
                    evidence=_normalize_evidence(verdict.evidence, job),
                    pass_threshold=threshold,
                )
            )
        elif verdict.status == RULE_STATUS_MISSING:
            results.append(
                _build_result(
                    rule,
                    status=RULE_STATUS_MISSING,
                    raw_score=0.0,
                    reason=verdict.reason.strip() or RULE_MISSING_DEFAULT_REASON,
                    evidence=[],
                    pass_threshold=threshold,
                )
            )
        else:
            results.append(
                _build_result(
                    rule,
                    status=RULE_STATUS_NOT_APPLICABLE,
                    raw_score=None,
                    reason=verdict.reason.strip() or RULE_NOT_APPLICABLE_REASON,
                    evidence=[],
                    pass_threshold=threshold,
                )
            )
    return results


__all__ = [
    "FIXED_RULE_FAIL_REASON",
    "FIXED_RULE_PASS_REASON",
    "RULE_JUDGE_FAILED_CODE",
    "RULE_JUDGE_FAILED_MESSAGE",
    "RULE_MISSING_DEFAULT_REASON",
    "RULE_NOT_APPLICABLE_REASON",
    "RULE_SCORED_DEFAULT_REASON",
    "RULE_STATUS_MISSING",
    "RULE_STATUS_NOT_APPLICABLE",
    "RULE_STATUS_SCORED",
    "RuleJudgeError",
    "RuleJudgement",
    "judge_rules",
]
