"""同步问答一轮的阶段观测：一条结构化日志，不落表、不改任何对外响应。

与 ``chat_metric/meter.py`` 的分工：TurnMeter 写指标表（DB 台账），这里只往 ``logger``
打**一条**便于运维排查的观测行——一眼看出本轮时间花在授权 / 向量化 / 向量检索 / 关键词 /
融合 / 重排 / 判定 / 生成 / 落库哪一段，模型用了多少 token、调了几次、``finish_reason`` 是什么。

两条硬约束：

1. **观测失败绝不影响问答**：字段缺失按「零 / 空」处理，日志采集异常一律吞掉——观测是
   副产物，不能因为它让答案或落库翻车（契约 #08–#15 冻结）；
2. **只作用于同步链路**：流式问答有自己的一套帧与用量上报，本模块不参与。
"""

from typing import Any

from app.core.logger import logger

#: 观测行的固定前缀，便于日志检索与用例断言
TURN_OBSERVE_TAG = "同步问答轮观测"

#: 检索服务内部切分出的阶段耗时键（``natural_language_search`` 写入）
_RETRIEVAL_KEYS = ("authorize_ms", "embed_ms", "vector_ms", "keyword_ms", "fuse_ms", "rerank_ms")


class ChatTurnObservation:
    """一轮同步问答的观测累加器：编排层与检索 / 生成各段就地填字段，收尾打一条日志。

    用可变对象而非返回值：`answer()` 的对外口径仍是纯文本（一次性出口不带用量），
    观测只借一个旁路收集器把 token / 调用次数 / ``finish_reason`` 带回编排层，不动接缝签名。
    """

    def __init__(self, *, request_id: str = "", session_id: str = "") -> None:
        self.request_id = request_id
        self.session_id = session_id
        # 检索内部阶段（毫秒；未采集为 None，运维侧据此判断「这一段没跑或没埋点」）
        self.authorize_ms: int | None = None
        self.embed_ms: int | None = None
        self.vector_ms: int | None = None
        self.keyword_ms: int | None = None
        self.fuse_ms: int | None = None
        self.rerank_ms: int | None = None
        self.rerank_skipped = False
        # 编排层阶段（毫秒）
        self.judge_ms: int | None = None
        self.generate_ms: int | None = None
        self.persist_ms: int | None = None
        # 模型用量（未调用模型则保持零 / None）
        self.model_calls = 0
        self.retries = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.reasoning_tokens = 0
        self.finish_reason: str | None = None
        # 同步预算余量（毫秒）：编排层收尾按 ``KB_CHAT_SYNC_BUDGET_SECONDS`` 的实际剩余填入
        self.budget_remaining_ms: int | None = None

    def absorb_retrieval(self, timing: dict[str, Any] | None) -> None:
        """折叠检索服务给出的分段耗时；缺键不动，多余键忽略。

        Args:
            timing: ``natural_language_search`` 写入的分段字典，可为空。
        """
        if not timing:
            return
        for key in _RETRIEVAL_KEYS:
            value = timing.get(key)
            if isinstance(value, int) and value >= 0:
                setattr(self, key, value)
        self.rerank_skipped = bool(timing.get("rerank_skipped", False))

    def absorb_generation(self, usage: dict[str, Any] | None) -> None:
        """折叠生成接缝带回的模型用量；缺键保持零 / None。

        Args:
            usage: 生成实现写入的用量字典，可为空。
        """
        if not usage:
            return
        for key in ("model_calls", "retries", "input_tokens", "output_tokens", "reasoning_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                setattr(self, key, value)
        finish = usage.get("finish_reason")
        if isinstance(finish, str) and finish:
            self.finish_reason = finish

    def fields(self) -> dict[str, Any]:
        """观测行的字段字典（键恒定存在，取值可为 None）。"""
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "authorize_ms": self.authorize_ms,
            "embed_ms": self.embed_ms,
            "vector_ms": self.vector_ms,
            "keyword_ms": self.keyword_ms,
            "fuse_ms": self.fuse_ms,
            "rerank_ms": self.rerank_ms,
            "rerank_skipped": self.rerank_skipped,
            "judge_ms": self.judge_ms,
            "generate_ms": self.generate_ms,
            "persist_ms": self.persist_ms,
            "model_calls": self.model_calls,
            "retries": self.retries,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "finish_reason": self.finish_reason,
            "budget_remaining_ms": self.budget_remaining_ms,
        }

    def log(self) -> None:
        """打一条结构化观测日志；采集或输出异常一律吞掉，绝不影响答案与落库。"""
        try:
            logger.info("{} {}", TURN_OBSERVE_TAG, self.fields())
        except Exception:  # noqa: BLE001 观测是副产物，任何失败都不得外溢
            pass


__all__ = ["TURN_OBSERVE_TAG", "ChatTurnObservation"]
