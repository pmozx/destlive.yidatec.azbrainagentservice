"""切片参数与 token 估算回归（#03）。

``count_tokens`` 是观测口径的确定性估算（无分词器资源、离线可跑），用例锁行为而不是锁公式：
空文本 0、中文按字、拉丁连续串按 4 字符 1 token、空白不计。
``chunk_params`` 的资源类型覆盖来自配置，非法组合必须整组回落全局值。
"""

import pytest

from app.config.setting import settings
from app.core.rag.chunker import ChunkParams, chunk_params, count_tokens, split_text


def _global_params() -> ChunkParams:
    return ChunkParams(settings.PARSE_CHUNK_SIZE, settings.PARSE_CHUNK_OVERLAP, settings.PARSE_CHUNK_MIN)


# ── token 估算 ───────────────────────────────────────────────────────


def test_count_tokens_estimates_cjk_latin_and_whitespace() -> None:
    assert count_tokens("") == 0
    assert count_tokens("  \n\t ") == 0  # 空白不计
    assert count_tokens("你好") == 2  # 中文按字
    assert count_tokens("你好！") == 3  # 全角标点同样按字
    assert count_tokens("vpn") == 1  # 拉丁串 ceil(3/4)
    assert count_tokens("abcde") == 2  # ceil(5/4)
    assert count_tokens("中文 mixed 正文") == 6  # 中文 4 字 + 「mixed」ceil(5/4)=2


# ── 资源类型级覆盖 ───────────────────────────────────────────────────


def test_chunk_params_defaults_to_global(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "PARSE_CHUNK_OVERRIDES", {})
    assert chunk_params() == _global_params()
    assert chunk_params("faq") == _global_params()


def test_chunk_params_applies_partial_and_case_insensitive_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "PARSE_CHUNK_OVERRIDES", {"faq": {"size": 400}})
    resolved = chunk_params("  FAQ ")
    assert resolved == ChunkParams(
        400, settings.PARSE_CHUNK_OVERLAP, min(settings.PARSE_CHUNK_MIN, 400)
    )
    assert chunk_params("document") == _global_params()  # 未覆盖的类型沿用全局


@pytest.mark.parametrize(
    "override",
    [
        {"size": "400"},  # 非整数
        {"size": 0},  # 长度必须为正
        {"size": 400, "overlap": 400},  # overlap 必须小于 size
        {"size": 400, "overlap": -1},
        {"min": -1},
    ],
)
def test_chunk_params_falls_back_on_invalid_override(
    monkeypatch: pytest.MonkeyPatch, override: dict[str, object]
) -> None:
    """半套覆盖比不覆盖更难排查：任何非法字段都整组回落全局值。"""
    monkeypatch.setattr(settings, "PARSE_CHUNK_OVERRIDES", {"faq": override})
    assert chunk_params("faq") == _global_params()


# ── 切片输出 ─────────────────────────────────────────────────────────


def test_split_text_assigns_token_counts() -> None:
    chunks = split_text("# 标题\n\n" + "正文。" * 60, chunk_size=120, overlap=0)
    assert chunks
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.token_count == count_tokens(chunk.content) > 0 for chunk in chunks)


def test_split_text_merges_short_pieces_with_min_chars() -> None:
    """``min_chars`` 控制短片段并回：默认阈值下两段各成一片，调高后并成一片。"""
    text = "甲" * 20 + "\n\n" + "乙" * 20

    loose = split_text(text, chunk_size=40, overlap=0, min_chars=0)
    assert len(loose) == 2

    merged = split_text(text, chunk_size=40, overlap=0, min_chars=25)
    assert len(merged) == 1
    assert "甲" in merged[0].content and "乙" in merged[0].content
    assert merged[0].token_count == count_tokens(merged[0].content)
