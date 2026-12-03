"""建议元数据的正文采样（``text_sample.sample_document``）纯函数回归。

守住四条口径：**先剥页标记**（与预算无关，短文档也剥）、**结构优先**（整节装不下时至少保住
标题）、**两头先满足**（中段让位）、**硬不超预算**（跳接标记也要计费）。

不连数据库、不连模型；送模型后的行为见 ``test_parse_suggest.py``。
"""

from app.modules.kb.parse_job.text_sample import sample_document


def test_within_budget_only_strips_page_markers() -> None:
    """没超预算时不删正文，但页标记一定剥掉（内部记号不该进模型）。"""
    text = "<<<PAGE 1>>>\n\n# 手册\n\n正文一句。"

    sampled = sample_document(text, budget=1000)

    assert "正文一句。" in sampled
    assert "<<<PAGE" not in sampled


def test_zero_budget_sends_nothing() -> None:
    """预算为 0 视为「什么都不送」，不给负数切片留下的怪结果。"""
    assert sample_document("# 标题\n\n正文。", budget=0) == ""


def test_headings_survive_even_when_bodies_do_not() -> None:
    """整节装不下时至少保住标题：模型看得见骨架，才写得出覆盖全篇的摘要。"""
    text = "\n\n".join(
        f"## 第{index}节\n\n" + f"第{index}节的正文很长，需要挤掉才能塞进预算。" * 8 for index in range(1, 9)
    )

    sampled = sample_document(text, budget=120)

    assert "## 第1节" in sampled and "## 第8节" in sampled
    assert len(sampled) <= 120


def test_document_without_headings_keeps_both_ends() -> None:
    """通篇没有标题时退回头尾两截：结尾同样有信息量，不该只喂开头。"""
    text = "开头。" + "中段内容。" * 200 + "结尾。"

    sampled = sample_document(text, budget=100)

    assert sampled.startswith("开头。")
    assert sampled.endswith("结尾。")
    assert "中段内容。" * 50 not in sampled
    assert len(sampled) <= 100


def test_elision_marker_is_charged_against_the_budget() -> None:
    """跳接标记也计费：拼完的总长不会「理论上超预算」。"""
    text = "\n\n".join(f"## 第{index}节\n\n正文。" * 2 for index in range(1, 30))

    sampled = sample_document(text, budget=200)

    assert len(sampled) <= 200
