"""预测 `/v3` 请求观测：每次 01 / 02 请求收尾打**一行**结构化日志。

字段与设计 §七对齐：``request_id`` / ``event_id`` / ``config_version`` / ``facts_ref`` /
``scene`` / ``outbound_ms`` / ``cache_hit`` / ``retry_count`` / ``rule_hits`` /
``card_count`` / ``answer_source`` / ``result_code``（外加 ``http_status`` 便于直接看 HTTP 结果）。
不落表、不改任何对外响应；采集或输出异常一律吞掉，观测是副产物，不能因为日志翻车影响业务。

两条取值口径：

1. **只落标识与计数，不落业务正文**：从请求正文只抽取四个标识字符串与场景（不碰
   ``message`` 与其它字段）；``rule_hits`` 为返回卡片 ``matched_rule_ids`` 去重后的规则数；
   ``answer_source`` 只取 ``model`` / ``fallback``，未生成话术（失败、02 无卡、回放）保持 None；
2. **请求内旁路收集**：路由进入时建实例并放进 ``ContextVar``，缓存、出站、引擎、话术各层
   通过模块级 ``record_*`` 函数就地填字段，路由收尾统一 ``finish`` 与 ``log``。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

from app.core.logger import logger

#: 观测行的固定前缀，便于日志检索与用例断言
DEC_OBSERVE_TAG = "预测请求观测"

#: 允许写入观测行的请求正文字段（只取标识，不碰 message 等业务内容）
_BODY_IDENTIFIER_KEYS: tuple[str, ...] = ("request_id", "config_version", "facts_ref", "scene")

#: 话术来源允许值
_ANSWER_SOURCES: frozenset[str] = frozenset({"model", "fallback"})

_CURRENT: ContextVar[DecRequestObservation | None] = ContextVar(
    "dec_request_observation",
    default=None,
)


def _identifier(value: object) -> str | None:
    """把候选标识归一成可记录字符串：非字符串或去空白后为空返回 None（原值不裁剪）。"""
    if isinstance(value, str) and value.strip():
        return value
    return None


class DecRequestObservation:
    """一次 01 / 02 请求的观测累加器：各层就地填字段，路由收尾打一条日志。"""

    def __init__(self) -> None:
        self.request_id: str | None = None
        self.event_id: str | None = None
        self.config_version: str | None = None
        self.facts_ref: str | None = None
        self.scene: str | None = None
        self.outbound_ms: int = 0
        self.cache_hit: bool = False
        self.retry_count: int = 0
        self.rule_hits: int = 0
        self.card_count: int = 0
        self.answer_source: str | None = None
        self.result_code: str | None = None
        self.http_status: int | None = None

    def absorb_request_body(self, payload: object) -> None:
        """从已缓存的请求正文抽取允许记录的标识字段；其它字段一律不碰。

        Args:
            payload: 已解析的请求正文（可能不是对象）；任何异常都吞掉。
        """
        try:
            if not isinstance(payload, dict):
                return
            for key in _BODY_IDENTIFIER_KEYS:
                value = _identifier(payload.get(key))
                if value is not None:
                    setattr(self, key, value)
            event = payload.get("event")
            if isinstance(event, dict):
                event_id = _identifier(event.get("id"))
                if event_id is not None:
                    self.event_id = event_id
        except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
            pass

    def record_scene(self, scene: str) -> None:
        """记录本次判定使用的视角场景。

        Args:
            scene: ``HOME`` 或 ``CHAT``。
        """
        if _identifier(scene) is not None:
            self.scene = scene

    def record_outbound_ms(self, elapsed_ms: float) -> None:
        """累加一次出站回查耗时（毫秒，负数按 0 计）。

        Args:
            elapsed_ms: 本次 03/04 回查编排耗时（毫秒）。
        """
        self.outbound_ms += max(0, int(round(elapsed_ms)))

    def record_retry(self) -> None:
        """记录一次出站失败后的重试。"""
        self.retry_count += 1

    def record_cache_hit(self, hit: bool) -> None:
        """记录 03 配置快照是否命中进程内缓存。

        Args:
            hit: 命中缓存为 True，回源加载为 False。
        """
        self.cache_hit = bool(hit)

    def record_answer_source(self, source: str) -> None:
        """记录话术来源（只接受 ``model`` / ``fallback``）。

        Args:
            source: 话术来源标识。
        """
        if source in _ANSWER_SOURCES:
            self.answer_source = source

    def record_cards(self, cards: Iterable[Any]) -> None:
        """记录判定产出的卡片数与规则命中数（按卡片 ``matched_rule_ids`` 去重计数）。

        Args:
            cards: 本次返回的领域卡片序列。
        """
        items = list(cards)
        rule_ids: set[str] = set()
        for card in items:
            matched = getattr(card, "matched_rule_ids", ())
            if isinstance(matched, (list, tuple, set, frozenset)):
                rule_ids.update(str(rule_id) for rule_id in matched)
        self.card_count = len(items)
        self.rule_hits = len(rule_ids)

    def record_response_body(self, body: object) -> None:
        """从回执响应体补齐卡片数与规则命中数（幂等回放路径用）。

        Args:
            body: 首次成功响应体字典；形状不符时忽略。
        """
        try:
            if not isinstance(body, dict):
                return
            cards = body.get("cards")
            if not isinstance(cards, list):
                return
            rule_ids: set[str] = set()
            for card in cards:
                if not isinstance(card, dict):
                    continue
                matched = card.get("matched_rule_ids")
                if isinstance(matched, list):
                    rule_ids.update(str(rule_id) for rule_id in matched)
            self.card_count = len(cards)
            self.rule_hits = len(rule_ids)
        except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
            pass

    def finish(self, *, status_code: int, result_code: str) -> None:
        """写入最终 HTTP 状态与结果码。

        Args:
            status_code: 对外 HTTP 状态码。
            result_code: 成功为 ``OK``，失败为契约错误码（如 ``INVALID_SIGNATURE``）。
        """
        self.http_status = int(status_code)
        self.result_code = result_code

    def fields(self) -> dict[str, Any]:
        """观测行的字段字典（键恒定存在，取值可为 None）。"""
        return {
            "request_id": self.request_id,
            "event_id": self.event_id,
            "config_version": self.config_version,
            "facts_ref": self.facts_ref,
            "scene": self.scene,
            "outbound_ms": self.outbound_ms,
            "cache_hit": self.cache_hit,
            "retry_count": self.retry_count,
            "rule_hits": self.rule_hits,
            "card_count": self.card_count,
            "answer_source": self.answer_source,
            "result_code": self.result_code,
            "http_status": self.http_status,
        }

    def log(self) -> None:
        """打一条结构化观测日志；采集或输出异常一律吞掉，绝不影响请求结果。"""
        try:
            logger.info("{} {}", DEC_OBSERVE_TAG, self.fields())
        except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
            pass


def current_observation() -> DecRequestObservation | None:
    """取当前请求的观测累加器；非 /v3 请求或未进入路由作用域时为 None。"""
    try:
        return _CURRENT.get()
    except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
        return None


@contextmanager
def observation_scope(observation: DecRequestObservation | None) -> Iterator[None]:
    """把观测实例绑定到当前请求上下文，退出时恢复原值。

    Args:
        observation: 本次请求的观测累加器；None 表示该作用域内不采集。

    Yields:
        None: 上下文内各层可通过模块级 ``record_*`` 函数写入字段。
    """
    token: Token[DecRequestObservation | None] = _CURRENT.set(observation)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def _record(apply: Any) -> None:
    """把一次写入动作应用到当前观测；无观测或写入异常一律吞掉。

    Args:
        apply: 接收观测实例的写入函数。
    """
    observation = current_observation()
    if observation is None:
        return
    try:
        apply(observation)
    except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
        pass


def record_scene(scene: str) -> None:
    """记录判定视角场景（无观测时静默跳过）。

    Args:
        scene: ``HOME`` 或 ``CHAT``。
    """
    _record(lambda observation: observation.record_scene(scene))


def record_outbound_ms(elapsed_ms: float) -> None:
    """累加出站回查耗时（毫秒；无观测时静默跳过）。

    Args:
        elapsed_ms: 本次 03/04 回查编排耗时（毫秒）。
    """
    _record(lambda observation: observation.record_outbound_ms(elapsed_ms))


def record_retry() -> None:
    """记录一次重试（无观测时静默跳过）。"""
    _record(lambda observation: observation.record_retry())


def record_cache_hit(hit: bool) -> None:
    """记录 03 缓存命中与否（无观测时静默跳过）。

    Args:
        hit: 命中缓存为 True，回源加载为 False。
    """
    _record(lambda observation: observation.record_cache_hit(hit))


def record_cards(cards: Iterable[Any]) -> None:
    """记录卡片数与规则命中数（无观测时静默跳过）。

    Args:
        cards: 本次返回的领域卡片序列。
    """
    _record(lambda observation: observation.record_cards(cards))


def record_response_body(body: object) -> None:
    """从回执响应体补齐卡片计数（无观测时静默跳过）。

    Args:
        body: 首次成功响应体字典。
    """
    _record(lambda observation: observation.record_response_body(body))


def record_answer_source(source: str) -> None:
    """记录话术来源（无观测时静默跳过）。

    Args:
        source: ``model`` 或 ``fallback``。
    """
    _record(lambda observation: observation.record_answer_source(source))


__all__ = [
    "DEC_OBSERVE_TAG",
    "DecRequestObservation",
    "current_observation",
    "observation_scope",
    "record_answer_source",
    "record_cache_hit",
    "record_cards",
    "record_outbound_ms",
    "record_response_body",
    "record_retry",
    "record_scene",
]
