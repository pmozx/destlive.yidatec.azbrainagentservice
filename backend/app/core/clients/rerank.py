"""重排序客户端：llama.cpp ``--rerank``（Jina / Cohere 同构报文）交叉编码器打分，用于召回后精排。

口径：
1. 输入是「1 个 query + N 个候选文本」，输出是候选的原始下标与相关度分数，**下标必须回指入参**，
   否则调用方拿到的文本与分数会错位；
2. 服务端已加载单个模型时可不传 model；传了会原样下发，便于多模型对比；
3. 重试次数固定 1：精排属在线链路的尾段，宁可快速失败由上层降级，也不要在超时上叠加重试。

连接方式只来自配置表的默认重排序行（ADR-0009）：``base_url`` / ``model`` / ``timeout`` 是行列；
``score_is_logit`` 来自行里的 ``default_config_json``——llama.cpp 返回交叉编码器 logit（可正可负），
Jina / Cohere 同构服务直接返回 0–1 概率，归一化在 ``app.core.chat.rerank`` 按它分流。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import status

from app.core.exceptions import CustomException

from .base import BaseHttpClient

#: llama.cpp / Jina / Cohere 同构的重排序路径：三类服务都固定在这里，配置行不暴露它
RERANK_PATH = "/v1/rerank"
#: 内置保底：单次请求超时（秒），与「模型配置」新建重排序行的默认模板一致
DEFAULT_TIMEOUT_SECONDS: float = 30.0


@dataclass(frozen=True)
class RerankHit:
    """一条精排结果：原候选下标 + 相关度 + 原文（便于直接拼上下文）。"""

    index: int
    score: float
    document: str


class RerankClient(BaseHttpClient):
    """重排序客户端。"""

    service_name = "重排序服务"

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        model: str = "",
        timeout: float | None = None,
        score_is_logit: bool = True,
    ) -> None:
        """按配置行构造：地址必填，其余没写就用内置保底值。

        Args:
            base_url: 配置行的 ``base_url``；允许为空串，调用时才 503。
            api_key: 配置行的 ``api_key``；为空不带 Authorization。
            model: 传给服务的模型名；空则不下发（服务端只加载一个模型时可不传）。
            timeout: 单次请求超时（秒）。
            score_is_logit: 服务端返回的是交叉编码器 logit（true）还是 0–1 概率（false）。
        """
        super().__init__(
            base_url,
            timeout=timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS,
            max_retries=1,
            api_key=api_key,
        )
        self.model = model or ""
        self.score_is_logit = score_is_logit

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ) -> list[RerankHit]:
        """按相关度降序返回候选（``top_n`` 缺省返回全部）；``timeout`` 覆盖单次调用预算。

        Args:
            query: 查询原文；空白直接 400（没有 query 无法精排）。
            documents: 候选正文（调用方拼好标题与正文）。
            top_n: 最多返回条数；``None`` 返回全部。
            model: 覆盖实例上的模型名；``None`` 用构造时的。
            timeout: 单次请求超时（秒）；``None`` 用客户端超时。

        Returns:
            按相关度降序的命中；下标回指 ``documents``。
        """
        if not query or not query.strip():
            raise CustomException(msg="重排序 query 不能为空", status_code=status.HTTP_400_BAD_REQUEST)
        candidates = [str(document) for document in documents]
        if not candidates:
            return []
        if top_n is not None and top_n <= 0:
            raise CustomException(msg="top_n 必须大于 0", status_code=status.HTTP_400_BAD_REQUEST)

        payload: dict[str, object] = {"query": query, "documents": candidates}
        if top_n is not None:
            payload["top_n"] = top_n
        model_name = model or self.model
        if model_name:
            payload["model"] = model_name

        data = await self.post_json(RERANK_PATH, payload, timeout=timeout)
        results = data.get("results") or data.get("data") or []
        hits: list[RerankHit] = []
        for item in results:
            raw_index = item.get("index")
            if raw_index is None or not 0 <= int(raw_index) < len(candidates):
                continue  # 越界下标直接丢弃，避免文本与分数错配
            hits.append(
                RerankHit(
                    index=int(raw_index),
                    score=float(item.get("relevance_score", item.get("score", 0.0)) or 0.0),
                    document=candidates[int(raw_index)],
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits if top_n is None else hits[:top_n]
