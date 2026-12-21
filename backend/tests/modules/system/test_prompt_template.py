"""提示词模板的发布版解析与渲染（``system/prompt_template/service.py``）回归。

守住四条：

1. **发布版靠 status 说话**：同 ``name`` 下取 ``version`` 最大的 ``active`` 行，``draft`` /
   ``retired`` 不参与装配——取「最新一行」会把没审完的草稿直接放上线；
2. **必填缺默认值即失败**：变量取值只来自模板 ``variables``，声明为必填（``null``）却没有
   默认值时抛可读错误并指明变量名，不静默渲染成空串；
3. **多余变量留痕**：声明了没用的变量记 warning，渲染照常成功；
4. **种子真能装配**：``sql/`` 里那条 KB 答题骨架能被渲染，且已被登记进种子表清单。

不连数据库：会话与 ``get_list`` 都是桩。
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.config.path_conf import SCRIPT_DIR
from app.modules.system.prompt_template import service as service_module
from app.modules.system.prompt_template.crud import SystemPromptTemplateCRUD
from app.modules.system.prompt_template.model import (
    STATUS_ACTIVE,
    STATUS_DRAFT,
    STATUS_RETIRED,
    SystemPromptTemplateModel,
)
from app.modules.system.prompt_template.service import (
    PromptTemplateError,
    RenderedPrompt,
    load_published,
    render_template,
    select_published,
)

SEED_FILE = "sbp_ai_system_prompt_template.json"


class _Recorder:
    """替身 logger：只记 warning 文本，便于断言「多余变量有没有留痕」。"""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: Any) -> None:
        self.warnings.append(message.format(*args))


class _FakeSession:
    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


def _row(**overrides: Any) -> SimpleNamespace:
    """一行模板版本（只带装配会读到的列）。"""
    base: dict[str, Any] = {
        "name": "kb_answer_system",
        "version": 1,
        "status": STATUS_ACTIVE,
        "template": "回答使用{{language}}。",
        "variables": {"language": "中文"},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _install(monkeypatch: pytest.MonkeyPatch, rows: list[SimpleNamespace]) -> list[dict[str, Any]]:
    """把取数换成返回 ``rows``；返回的列表记录每次查询的筛选条件。"""
    calls: list[dict[str, Any]] = []

    async def fake_get_list(self: Any, **kwargs: Any) -> list[SimpleNamespace]:
        calls.append(dict(kwargs))
        return list(rows)

    monkeypatch.setattr(service_module, "async_session_factory", _FakeSession)
    monkeypatch.setattr(SystemPromptTemplateCRUD, "get_list", fake_get_list)
    return calls


def test_select_published_takes_highest_active_version() -> None:
    """draft 版本号更大也不算：发布版是 active 里最大的版本。"""
    rows = [
        _row(version=1),
        _row(version=2, status=STATUS_ACTIVE),
        _row(version=3, status=STATUS_RETIRED),
        _row(version=4, status=STATUS_DRAFT),
    ]

    assert select_published(rows).version == 2
    assert select_published([_row(version=5, status=STATUS_DRAFT)]) is None


def test_render_substitutes_only_template_defaults() -> None:
    """变量只从模板默认值取：渲染后占位符消失，默认值原样落位。"""
    assert render_template("回答使用{{language}}。", {"language": "中文"}) == "回答使用中文。"
    assert render_template("没有占位符", {"language": "中文"}) == "没有占位符"


def test_rendered_prompt_rerenders_with_the_turn_language() -> None:
    """装配后仍能按本轮变量重渲染：语言来自请求，未声明的变量不会被塞进模板。"""
    prompt = RenderedPrompt(
        name="kb_answer_system",
        version=2,
        text="回答使用中文。",
        template="回答使用{{language}}。",
        variables={"language": "中文"},
    )

    assert prompt.render() == "回答使用中文。"
    assert prompt.render({"language": "English"}) == "回答使用English。", "契约 #14 的语言要真能进提示词"
    assert prompt.render({"language": "English", "tone": "简洁"}) == "回答使用English。", "只采纳模板声明过的变量"
    assert RenderedPrompt(name="bone", version=1, text="BONE").render({"language": "English"}) == "BONE", (
        "没有原文时用装配期渲染好的正文"
    )


def test_render_fails_when_a_variable_has_no_default() -> None:
    """必填（``null``）与未声明的占位符都要失败，并指明是哪个变量。"""
    with pytest.raises(PromptTemplateError) as required:
        render_template("业务约束：{{business}}", {"business": None}, source="kb_answer_system@v2")
    assert "business" in str(required.value)
    assert "kb_answer_system@v2" in str(required.value), "报错要能定位到具体模板版本"

    with pytest.raises(PromptTemplateError) as undeclared:
        render_template("{{unknown}}")
    assert "unknown" in str(undeclared.value)


def test_unused_variables_are_reported_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """声明了没用到：渲染照常成功，但必须留一条 warning（多半是删占位符忘了同步）。"""
    recorder = _Recorder()
    monkeypatch.setattr(service_module, "logger", recorder)

    text = render_template("回答使用{{language}}。", {"language": "中文", "tone": "简洁"})

    assert text == "回答使用中文。"
    assert len(recorder.warnings) == 1
    assert "tone" in recorder.warnings[0]


async def test_load_published_renders_the_published_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """取数按 name 过滤，发布版渲染成可用的正文与版本号。"""
    calls = _install(
        monkeypatch,
        [_row(version=1, status=STATUS_RETIRED), _row(version=2, template="回答使用{{language}}。")],
    )

    prompt = await load_published("kb_answer_system")

    assert calls == [{"name": "kb_answer_system"}]
    assert (prompt.name, prompt.version, prompt.text) == ("kb_answer_system", 2, "回答使用中文。")


async def test_unpublished_template_gives_readable_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """只有草稿时装配方要拿到「未发布」的明确原因，而不是一段渲染好的空模板。"""
    _install(monkeypatch, [_row(version=3, status=STATUS_DRAFT)])

    with pytest.raises(PromptTemplateError) as unpublished:
        await load_published("kb_answer_system")

    assert "未发布" in str(unpublished.value)
    assert STATUS_ACTIVE in str(unpublished.value)


def test_seed_templates_are_renderable_and_registered() -> None:
    """种子：各场景的骨架都能渲染，且已登记进 ``prepare_init_models``。

    一条渲染不了的模板会让装配期直接失败（``PromptTemplateError``），所以「默认值能不能
    把自己渲染完」是种子自身必须满足的硬条件；KB 答题那条还要守住格式与安全边界；
    规则判定 v2 还要守住三态与无证据口径变量化，旅程话术还要守住纯文本与事实边界。
    """
    from app.scripts.initialize import InitializeData

    rows: list[dict[str, Any]] = json.loads((SCRIPT_DIR / SEED_FILE).read_text(encoding="utf-8"))

    names = {row["name"] for row in rows}
    assert names == {
        "kb_answer_system",
        "parse_faq_extract",
        "parse_suggested_meta",
        "kb_grade_judge",
        "qc_rule_judge",
        "qc_report_summary",
        "dec_answer",
    }

    rendered: dict[str, str] = {}
    for seed in rows:
        # 同名模板允许带多版本（FAQ 模板 v2 起）：这里只要求每条都是 kb 的发布版
        assert (seed["module"], seed["status"]) == ("kb", STATUS_ACTIVE)
        assert seed["version"] >= 1
        rendered[seed["name"]] = render_template(seed["template"], seed["variables"], source=seed["name"])
        assert "{{" not in rendered[seed["name"]], f"{seed['name']} 的种子默认值渲染不完"

    kb_answer = rendered["kb_answer_system"]
    assert "[1]" in kb_answer, "引用标注方式是这层的职责"
    assert "无法从现有资料中得到答案" in kb_answer, "无证据怎么办必须写死在这里"
    assert "中文" in kb_answer
    assert "Document/FAQ" in rendered["parse_suggested_meta"], "枚举取值来自 variables 默认值"
    # FAQ 模板最高版本要求模型自报 pages，页码不再由服务端反查正文
    assert '"pages"' in rendered["parse_faq_extract"]
    assert "<<<PAGE n>>>" in rendered["parse_faq_extract"]
    assert "拿不准时判 true" in rendered["kb_grade_judge"], "二判骨架要有「拿不准判 true」的偏置"
    qc_rule_judge_rows = [row for row in rows if row["name"] == "qc_rule_judge"]
    published_qc = [row for row in qc_rule_judge_rows if row["status"] == STATUS_ACTIVE]
    assert max(row["version"] for row in published_qc) == 2
    qc_v2 = next(row for row in qc_rule_judge_rows if row["version"] == 2)
    assert {"language", "no_evidence_policy"} <= set(qc_v2["variables"])
    qc_rule_judge = rendered["qc_rule_judge"]
    assert "scored" in qc_rule_judge and "missing" in qc_rule_judge and "not_applicable" in qc_rule_judge
    assert "注明缺失字段" in qc_rule_judge, "无证据口径默认值要写进发布版"
    assert "不得猜测补全" in qc_rule_judge
    assert "中文" in qc_rule_judge
    qc_report_summary = rendered["qc_report_summary"]
    assert "ai_summary" in qc_report_summary and "ticket_consistency" in qc_report_summary
    assert "improvement_advice" in qc_report_summary and "consistency_checks" in qc_report_summary
    assert "不要输出 knowledge 范围条目" in qc_report_summary
    assert "不得检索或臆造授权知识库" in qc_report_summary
    assert "中文" in qc_report_summary
    dec_answer = rendered["dec_answer"]
    assert "纯文本" in dec_answer and "2 至 3 句" in dec_answer
    assert "Markdown" in dec_answer and "列表" in dec_answer and "表情" in dec_answer
    assert "不得新增、删除或修改任务、状态与动作" in dec_answer
    assert "只依据给定的旅程、卡片与等待原因" in dec_answer
    assert "中文" in dec_answer
    assert SystemPromptTemplateModel in InitializeData.prepare_init_models
