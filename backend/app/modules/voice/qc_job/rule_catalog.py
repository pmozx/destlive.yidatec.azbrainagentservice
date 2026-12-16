"""规则目录（qc04）拉取、共享快照与选版冻结（AI 只拉不存 Q-13′）。

三条边界：

1. **不写库**：规则由 GSI 维护、AI 只拉不存，本模块不碰任何规则表；
   选版结果只返回 ``RuleSnapshot`` 供流水线一次性冻结进 ``qc_job.rule_set_snapshot``；
2. **出站收口**：目录读取只经 ``app/core/clients/gsi_contract.py``（ADR-0013 不变量：
   不写库、不自动重试、不缓存全局 client），本模块只负责「初始 1 次 + 最多重试 3 次」拉取编排与目录解析；
3. **共享窗口**：目录读取入口允许约 5 秒进程内共享快照（Q-05 裁决），窗口内的
   并发/连续任务复用同一份目录；``force_refresh=True`` 提供显式穿透强刷；
   连续拉取失败不回落旧快照，统一抛 ``RULE_CATALOG_UNAVAILABLE``。
"""

import asyncio
import copy
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config.setting import settings
from app.core.clients import gsi_contract
from app.core.logger import logger
from app.modules.voice.qc_job.service import VoiceQcJobSnapshot

#: v3 失败码与固定对外文案（错误码映射_v0.3.json）
RULE_CATALOG_UNAVAILABLE_MESSAGE = "规则目录暂不可用，请稍后重试"
RULE_RELEASE_NOT_FOUND_MESSAGE = "预选规则版本不存在"
RULE_SET_EMPTY_MESSAGE = "所选团队 / 分类当前无启用规则"

#: 目录拉取最大尝试次数（Q-05：连续失败 3 次后任务 failed + RULE_CATALOG_UNAVAILABLE）
CATALOG_FETCH_ATTEMPTS = 3

_BEIJING_TZ = timezone(timedelta(hours=8))
_CATEGORIES_PREFIX = "categories:"

_cache_lock = asyncio.Lock()
_cached_document: dict[str, Any] | None = None
_cached_at: float | None = None
#: 共享快照的拉取时刻（墙钟）：用于判断快照是否早于任务受理、属于「可能已存在的旧快照」
_cached_fetched_at: datetime | None = None


class RuleCatalogError(Exception):
    """目录/选版失败：携带 v3 失败码与固定对外中文说明。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _CatalogPayloadError(Exception):
    """qc04 响应体不可用（外层响应码非 200 或 data 结构不合法）。"""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


def reset_rule_catalog_cache() -> None:
    """清空进程内共享目录快照（测试隔离与进程内显式复位用）。"""
    global _cache_lock, _cached_document, _cached_at, _cached_fetched_at
    _cache_lock = asyncio.Lock()
    _cached_document = None
    _cached_at = None
    _cached_fetched_at = None


def _snapshot_fresh(now: float, *, min_fetched_at: datetime | None = None) -> bool:
    """判断进程内共享目录快照是否可复用：TTL 有效，且快照拉取时刻不早于 ``min_fetched_at``。"""
    ttl = float(settings.QC_RULE_CATALOG_TTL)
    if _cached_document is None or _cached_at is None or ttl <= 0:
        return False
    if (now - _cached_at) >= ttl:
        return False
    if min_fetched_at is not None and _cached_fetched_at is not None:
        # 快照早于任务受理：属于「可能已存在的旧快照」，不复用（同批后执行任务仍可共享同批新拉取）
        return _cached_fetched_at >= min_fetched_at
    return True


async def fetch_rule_catalog(
    *, force_refresh: bool = False, min_fetched_at: datetime | None = None
) -> dict[str, Any]:
    """读取 qc04 规则目录：窗口内复用进程内共享快照，失效、早于受理或强刷时向 GSI 拉取。

    任务首次执行（尚无冻结快照）必经本入口并传 ``min_fetched_at``（任务受理时刻）：
    复用仅限拉取时刻不早于受理时刻的快照，同批后执行任务因此仍能共享同批拉取。
    ``force_refresh=True`` 无条件绕过共享窗口强刷。连续失败不回落旧快照，
    统一抛 ``RuleCatalogError("RULE_CATALOG_UNAVAILABLE")``。

    Args:
        force_refresh: 为 True 时绕过共享窗口强制向 GSI 拉取新目录。
        min_fetched_at: 可复用的共享快照最早拉取时刻；传入任务受理时刻可避免复用旧快照。

    Returns:
        dict[str, Any]: 已通过基本结构校验的 RuleCatalog 数据（深拷贝，调用方可安全修改）。
    """
    global _cached_document, _cached_at, _cached_fetched_at
    now = time.monotonic()
    if not force_refresh and _snapshot_fresh(now, min_fetched_at=min_fetched_at):
        logger.debug(
            "qc04 目录复用进程内共享快照：age={:.3f}s",
            now - (_cached_at or now),
        )
        return copy.deepcopy(_cached_document)  # type: ignore[arg-type]
    async with _cache_lock:
        if not force_refresh and _snapshot_fresh(
            time.monotonic(), min_fetched_at=min_fetched_at
        ):
            return copy.deepcopy(_cached_document)  # type: ignore[arg-type]
        document = await _fetch_catalog_with_retries()
        _cached_document = document
        _cached_at = time.monotonic()
        _cached_fetched_at = datetime.now(timezone.utc)
        return copy.deepcopy(document)


async def _fetch_catalog_with_retries() -> dict[str, Any]:
    """按最多 3 次尝试拉取并解析目录；不可重试错误立即失败，耗尽抛不可用。"""
    last_detail = ""
    for attempt in range(1, CATALOG_FETCH_ATTEMPTS + 1):
        try:
            response = await gsi_contract.get_qc_rules()
        except gsi_contract.GsiContractError as exc:
            if not exc.retryable:
                logger.warning(
                    "qc04 目录拉取失败（不可重试）：attempt={} code={}",
                    attempt,
                    exc.code,
                )
                raise RuleCatalogError(
                    "RULE_CATALOG_UNAVAILABLE", RULE_CATALOG_UNAVAILABLE_MESSAGE
                ) from exc
            last_detail = exc.code
            logger.warning(
                "qc04 目录拉取失败（第 {}/{} 次）：code={}",
                attempt,
                CATALOG_FETCH_ATTEMPTS,
                exc.code,
            )
            continue
        try:
            return _parse_catalog_response(response.body)
        except _CatalogPayloadError as exc:
            last_detail = str(exc)
            logger.warning(
                "qc04 目录响应不可用（第 {}/{} 次）：{}",
                attempt,
                CATALOG_FETCH_ATTEMPTS,
                exc,
            )
            if not exc.retryable:
                raise RuleCatalogError(
                    "RULE_CATALOG_UNAVAILABLE", RULE_CATALOG_UNAVAILABLE_MESSAGE
                ) from exc
    raise RuleCatalogError(
        "RULE_CATALOG_UNAVAILABLE", RULE_CATALOG_UNAVAILABLE_MESSAGE
    ) from RuntimeError(last_detail)


def _parse_catalog_response(body: dict[str, Any] | None) -> dict[str, Any]:
    """校验 qc04 外层响应并返回 RuleCatalog（data）；外层 code 兼容 200 与 0。

    Args:
        body: 出站客户端解析出的 JSON 对象；非对象或为 None 时按可重试失败。

    Returns:
        dict[str, Any]: data 部分（RuleCatalog）。

    Raises:
        _CatalogPayloadError: 外层响应码非成功码或 data 结构不合法。
    """
    if not isinstance(body, dict):
        raise _CatalogPayloadError("响应不是 JSON 对象", retryable=True)
    code = body.get("code")
    if code not in (200, 0):
        retryable = isinstance(code, int) and not isinstance(code, bool) and (code >= 500 or code == 429)
        raise _CatalogPayloadError(f"外层响应码不在 {{200, 0}}：{code}", retryable=retryable)
    data = body.get("data")
    if not isinstance(data, dict):
        raise _CatalogPayloadError("data 不是对象", retryable=True)
    if not isinstance(data.get("teams"), list):
        raise _CatalogPayloadError("data.teams 缺失或不是数组", retryable=True)
    thresholds = data.get("thresholds")
    if not isinstance(thresholds, dict) or "improve" not in thresholds or "pass" not in thresholds:
        raise _CatalogPayloadError("data.thresholds 缺失 improve/pass", retryable=True)
    return data


def _parse_beijing_time(value: Any) -> datetime | None:
    """把北京时间墙钟字符串解析成 UTC+08:00 时间；不带时区按北京时间解释。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_BEIJING_TZ)
    return parsed.astimezone(_BEIJING_TZ)


def _as_team_id(value: Any, fallback: int) -> int:
    """取团队 ID：非空且可转整数时用之，否则回落任务/主单的 bus_team_id。"""
    try:
        if value is not None and str(value).strip():
            return int(value)
    except (TypeError, ValueError):
        pass
    return int(fallback)


def _find_team(document: dict[str, Any], team_id: int) -> dict[str, Any] | None:
    """在目录 teams 中按 bus_team_id 找团队。"""
    teams = document.get("teams")
    if not isinstance(teams, list):
        return None
    for team in teams:
        if not isinstance(team, dict):
            continue
        try:
            if int(team.get("bus_team_id")) == team_id:
                return team
        except (TypeError, ValueError):
            continue
    return None


def _selection_targets(job: VoiceQcJobSnapshot) -> list[tuple[int, str | None]]:
    """选版目标：有子单逐子单取 (bus_team_id, close_time)；无子单取 interaction 基准。"""
    interaction = job.interaction or {}
    if job.tickets:
        targets: list[tuple[int, str | None]] = []
        for ticket in job.tickets:
            team_id = _as_team_id(ticket.get("bus_team_id"), job.bus_team_id)
            close_time = ticket.get("close_time") or interaction.get("close_time")
            targets.append((team_id, close_time))
        return targets
    team_id = _as_team_id(interaction.get("bus_team_id"), job.bus_team_id)
    return [(team_id, interaction.get("close_time"))]


def _select_enabled_categories(
    team: dict[str, Any], close_time: datetime | None
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """按关单时间在团队启用分类里逐个选版（effective_at ≤ close_time 且 release_id 数值最大）。"""
    categories = team.get("categories")
    if close_time is None or not isinstance(categories, list):
        return []
    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for category in categories:
        if not isinstance(category, dict):
            continue
        releases = category.get("releases")
        if not isinstance(releases, list):
            continue
        best_release: dict[str, Any] | None = None
        best_id: int | None = None
        for release in releases:
            if not isinstance(release, dict):
                continue
            effective_at = _parse_beijing_time(release.get("effective_at"))
            if effective_at is None or effective_at > close_time:
                continue
            try:
                release_numeric = int(str(release.get("release_id")))
            except (TypeError, ValueError):
                continue
            if best_id is None or release_numeric > best_id:
                best_id = release_numeric
                best_release = release
        if best_release is not None:
            selected.append((category, best_release))
    return selected


def _combo_release_id(selection: list[tuple[dict[str, Any], dict[str, Any]]]) -> str:
    """把选中的分类发布拼成整包发布标识（categories: + 各 release_id 用 - 连接）。"""
    ids = [str(release.get("release_id") or "") for _, release in selection]
    return f"{_CATEGORIES_PREFIX}{'-'.join(ids)}"


def _preselected_release_id(job: VoiceQcJobSnapshot) -> str | None:
    """取 assignment_context 中第一个非空 release_id（GSI 预选，原样保留）。"""
    for context in job.assignment_context or []:
        value = context.get("release_id")
        if value is not None and str(value).strip():
            return str(value)
    return None


def _parse_release_ids(release_id: str) -> list[str] | None:
    """从预选标识里拆出分类 release_id 列表；格式不合法返回 None。"""
    if not release_id.startswith(_CATEGORIES_PREFIX):
        return None
    suffix = release_id[len(_CATEGORIES_PREFIX) :]
    if not suffix:
        return None
    ids = suffix.split("-")
    if any(not item.strip() for item in ids):
        return None
    return ids


def _resolve_preset_selection(
    team: dict[str, Any], release_ids: list[str]
) -> list[tuple[dict[str, Any], dict[str, Any]]] | None:
    """按预选 release_id 在团队启用分类里定位发布；任一 ID 找不到返回 None。"""
    remaining = set(release_ids)
    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    categories = team.get("categories")
    if not isinstance(categories, list):
        return None
    for category in categories:
        if not isinstance(category, dict):
            continue
        releases = category.get("releases")
        if not isinstance(releases, list):
            continue
        for release in releases:
            if not isinstance(release, dict):
                continue
            release_id = str(release.get("release_id") or "")
            if release_id in remaining:
                selected.append((category, release))
                remaining.discard(release_id)
    if remaining:
        return None
    return selected


def _threshold_value(value: Any, fallback: float) -> float | int:
    """阈值取数值原样，缺失/非数值回落默认值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return value


def build_rule_snapshot(job: VoiceQcJobSnapshot, document: dict[str, Any]) -> dict[str, Any]:
    """按业务团队 + 关单时间逐子单选版并装配 RuleSnapshot；GSI 预选优先且原样保留。

    有子单时逐子单按各自 ``bus_team_id`` + ``close_time`` 重算（``is_primary`` 不参与）；
    无子单按 ``interaction.bus_team_id`` + ``interaction.close_time`` 重算。
    存在预选 ``assignment_context[].release_id`` 时以预选为准，与目录重算不一致仅记
    warning 日志不报错；预选不存在于目录抛 ``RULE_RELEASE_NOT_FOUND``；最终无启用规则抛
    ``RULE_SET_EMPTY``。

    Args:
        job: 任务只读快照（取 tickets / interaction / assignment_context / bus_team_id）。
        document: qc04 返回的 RuleCatalog 数据（已通过基本结构校验）。

    Returns:
        dict[str, Any]: 符合 v3 RuleSnapshot 形状的冻结快照（release_id 原样为预选值或重算值）。
    """
    targets = _selection_targets(job)
    first_team_id = targets[0][0] if targets else int(job.bus_team_id)
    preset = _preselected_release_id(job)
    recomputed_combos: list[str] = []
    recomputed_selection: list[tuple[dict[str, Any], dict[str, Any]]] | None = None
    recomputed_team: dict[str, Any] | None = None

    for team_id, close_time in targets:
        target_team = _find_team(document, team_id)
        if target_team is None or str(target_team.get("status")) != "1":
            continue
        selection = _select_enabled_categories(target_team, _parse_beijing_time(close_time))
        if not selection:
            continue
        recomputed_combos.append(_combo_release_id(selection))
        if recomputed_selection is None:
            recomputed_selection = selection
            recomputed_team = target_team

    recomputed: str | None = None
    if recomputed_combos:
        distinct_combos = list(dict.fromkeys(recomputed_combos))
        recomputed = distinct_combos[0]
        if len(distinct_combos) > 1:
            logger.warning(
                "qc04 多子单目录重算规则版本不一致，取首个子单组合：job_id={} combos={}",
                job.job_id,
                distinct_combos,
            )
    if preset is not None and recomputed != preset:
        logger.warning(
            "qc04 目录重算规则版本与 GSI 预选不一致，采用预选值：job_id={} preset={} recomputed={}",
            job.job_id,
            preset,
            recomputed,
        )

    if preset is not None:
        release_id = preset
        preset_team = _find_team(document, first_team_id)
        if preset_team is None or str(preset_team.get("status")) != "1":
            raise RuleCatalogError(
                "RULE_RELEASE_NOT_FOUND", f"{RULE_RELEASE_NOT_FOUND_MESSAGE}：{preset}"
            )
        preset_ids = _parse_release_ids(preset)
        if preset_ids is None:
            raise RuleCatalogError(
                "RULE_RELEASE_NOT_FOUND", f"{RULE_RELEASE_NOT_FOUND_MESSAGE}：{preset}"
            )
        selected = _resolve_preset_selection(preset_team, preset_ids)
        if selected is None:
            raise RuleCatalogError(
                "RULE_RELEASE_NOT_FOUND", f"{RULE_RELEASE_NOT_FOUND_MESSAGE}：{preset}"
            )
        resolved_team = preset_team
    else:
        if recomputed is None or recomputed_selection is None or recomputed_team is None:
            raise RuleCatalogError("RULE_SET_EMPTY", RULE_SET_EMPTY_MESSAGE)
        release_id = recomputed
        selected = recomputed_selection
        resolved_team = recomputed_team

    frozen_categories: list[dict[str, Any]] = []
    frozen_rules: list[dict[str, Any]] = []
    rule_version_map: dict[str, str] = {}
    for category, release in selected:
        rules = [
            copy.deepcopy(rule)
            for rule in (release.get("rules") or [])
            if isinstance(rule, dict)
        ]
        if not rules:
            continue
        frozen_categories.append(
            {
                "category_id": str(release.get("category_id") or category.get("category_id") or ""),
                "name": str(release.get("name") or category.get("name") or ""),
                "weight": int(release.get("weight") or 0),
                "pass_score": _threshold_value(release.get("pass_score"), 70),
                "max_score": _threshold_value(release.get("max_score"), 100),
                "release_id": str(release.get("release_id") or ""),
                "version_no": int(release.get("version_no") or 1),
                "rules": rules,
            }
        )
        for rule in rules:
            frozen_rules.append(rule)
            rule_id = str(rule.get("rule_id") or "")
            if rule_id:
                rule_version_map[rule_id] = str(rule.get("version_no") or "")
    if not frozen_categories or not frozen_rules:
        raise RuleCatalogError("RULE_SET_EMPTY", RULE_SET_EMPTY_MESSAGE)

    thresholds = document.get("thresholds") if isinstance(document.get("thresholds"), dict) else {}
    team_name = str(resolved_team.get("team_name") or "")
    if not team_name and job.assignment_context:
        team_name = str(job.assignment_context[0].get("team_name") or "")
    snapshot: dict[str, Any] = {
        "schema_version": "4.0",
        "scoring_model": "category_rule",
        "score_owner": "ai",
        "team_id": int(resolved_team.get("bus_team_id") or first_team_id),
        "release_id": release_id,
        "source": "category_releases",
        "time_basis": "ticket_close_time",
        "categories": frozen_categories,
        "rules": frozen_rules,
        "rule_version_map": rule_version_map,
        "thresholds": {
            "improve": _threshold_value(thresholds.get("improve"), 60),
            "pass": _threshold_value(thresholds.get("pass"), 70),
        },
    }
    if team_name:
        snapshot["team_name"] = team_name
    return snapshot
