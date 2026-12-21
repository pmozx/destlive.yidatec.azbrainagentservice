"""座席辅助 CTI 匹配纯函数层：目录条目文本拼装（T-02）与余弦打分排序（T-06）。"""

import math
from collections.abc import Sequence

from .schema import CtiCatalogEntry, CtiCatalogSnapshot, CtiMatchCandidate


def build_entry_text(entry: CtiCatalogEntry) -> str:
    """按 T-02 拼装目录条目的匹配文本。

    主字段 ``description``、``app_name`` 非空白时按序在前；辅助字段 ``cti``、
    ``category``、``sub_category``、``configuration_item`` 非空白时依次追加；
    空白字符串视为未维护、跳过不参与；主字段均空时仅用 ``cti``（其非空由 T-18
    校验保证）。各字段按原值参与，``cti`` 不拆分、不做映射。

    Args:
        entry: 目录条目（至少填好七个契约字段）。

    Returns:
        str: 用换行连接的匹配文本（不含空项）。
    """
    main_parts = [value for value in (entry.description, entry.app_name) if value.strip()]
    if not main_parts:
        return entry.cti
    auxiliary = (entry.cti, entry.category, entry.sub_category, entry.configuration_item)
    parts = [*main_parts, *(value for value in auxiliary if value.strip())]
    return "\n".join(parts)


def score_catalog(
    snapshot: CtiCatalogSnapshot,
    query_vector: Sequence[float],
    threshold: int,
    max_results: int,
) -> tuple[CtiMatchCandidate, ...]:
    """在给定目录快照上计算查询向量的余弦匹配度并过滤排序。

    条目向量与查询向量分别做 L2 归一化后点积即余弦；匹配度按
    ``max(0, min(100, round(cos * 100)))`` 取整，只保留 ``percent >= threshold``
    的条目，按匹配度降序、同分 ``info_id`` 字符串升序排列，按 ``info_id`` 去重后
    截断到 ``max_results`` 条。纯函数，不访问网络、库或配置。

    Args:
        snapshot: 目录快照；空目录直接返回空结果。
        query_vector: 查询文本的向量，维度须与条目向量一致。
        threshold: 匹配度下限（含等于）；非正值时负余弦钳到 0 后仍可保留。
        max_results: 最多返回条数；非正值时返回空结果。

    Returns:
        tuple[CtiMatchCandidate, ...]: 有序候选；无命中或空目录为空元组。

    Raises:
        ValueError: 查询向量为空、维度不一致或含非有限值，或条目向量含非有限值。
    """
    if not snapshot.entries or max_results <= 0:
        return ()
    query = tuple(float(value) for value in query_vector)
    if not query:
        raise ValueError("查询向量为空")
    if not all(math.isfinite(value) for value in query):
        raise ValueError("查询向量含非有限值")
    query_norm = math.sqrt(sum(value * value for value in query))
    limit = int(max_results)
    scored: list[CtiMatchCandidate] = []
    for entry, vector in zip(snapshot.entries, snapshot.vectors, strict=True):
        if len(vector) != len(query):
            raise ValueError(f"向量维度不一致：query={len(query)} entry={len(vector)}")
        if not all(math.isfinite(value) for value in vector):
            raise ValueError("条目向量含非有限值")
        vector_norm = math.sqrt(sum(value * value for value in vector))
        if query_norm == 0.0 or vector_norm == 0.0:
            cosine = 0.0
        else:
            dot = sum(q * v for q, v in zip(query, vector, strict=True))
            cosine = max(-1.0, min(1.0, dot / (query_norm * vector_norm)))
        percent = max(0, min(100, round(cosine * 100)))
        if percent >= threshold:
            scored.append(CtiMatchCandidate(info_id=entry.info_id, percent=percent))
    scored.sort(key=lambda candidate: (-candidate.percent, candidate.info_id))
    selected: list[CtiMatchCandidate] = []
    seen: set[str] = set()
    for candidate in scored:
        if candidate.info_id in seen:
            continue
        seen.add(candidate.info_id)
        selected.append(candidate)
        if len(selected) >= limit:
            break
    return tuple(selected)
