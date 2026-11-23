"""提示词模板管理端（系统管理 → 提示词模板）：路由登记 + 服务层规则的回归测试。

守住五条（都是「页面能做错、但代码必须拦住」的规则）：

1. **版本只增不改**：新增版本的版本号由服务层按 ``max + 1`` 分配，落库即 ``draft``；
2. **占位符必须已声明**：正文里出现 ``variables`` 没声明的占位符，保存就拦（装配期一定炸）；
3. **发布是动作**：发布某版本时，同名的其它 active 必须降为 retired，否则「发布版」有两个；
4. **下线有两条硬拦截**：被智能体钉住的版本、断掉跟随者退路的最后一个 active 版本；
5. **写完成功就让装配快照过期**：不这么做，改了模板要等下一次取图才生效（页面看起来「点了没用」）。

不连数据库：模板与智能体配置的 CRUD 都是替身。
"""

from types import SimpleNamespace
from typing import Any

import pytest

from app import create_app
from app.core.exceptions import CustomException
from app.modules.system.agent_config.model import SystemAgentConfigModel
from app.modules.system.prompt_template import service as service_module
from app.modules.system.prompt_template.model import (
    STATUS_ACTIVE,
    STATUS_DRAFT,
    STATUS_RETIRED,
    SystemPromptTemplateModel,
)
from app.modules.system.prompt_template.schema import (
    SystemPromptTemplateCreateSchema,
    SystemPromptTemplateReferenceOutSchema,
)
from app.modules.system.prompt_template.service import (
    SystemPromptTemplateService,
    preview_template,
)

PROMPT_TEMPLATE_PATHS: dict[str, set[str]] = {
    "/api/v1/system/prompt-templates/list": {"get"},
    "/api/v1/system/prompt-templates/detail/{id}": {"get"},
    "/api/v1/system/prompt-templates/create": {"post"},
    "/api/v1/system/prompt-templates/publish/{id}": {"post"},
    "/api/v1/system/prompt-templates/retire/{id}": {"post"},
    "/api/v1/system/prompt-templates/preview": {"post"},
    "/api/v1/system/prompt-templates/references": {"get"},
}


def _template(id: int, **overrides: Any) -> SystemPromptTemplateModel:
    """一行模板版本（不落库）：字段全给值，避免直接实例化时取不到 ORM 默认值。"""
    row = SystemPromptTemplateModel(
        name="kb-answer",
        module="kb",
        version=1,
        template="你是知识库问答助手。",
        variables=None,
        remark=None,
        status=STATUS_ACTIVE,
    )
    row.id = id
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _agent(agent_key: str, **overrides: Any) -> SystemAgentConfigModel:
    """一行智能体配置（不落库）：引用关系测试只需名字、版本与启用态。"""
    row = SystemAgentConfigModel(
        agent_key=agent_key,
        agent_name=agent_key,
        model_config_key="kb-answer",
        prompt_template_name="kb-answer",
        prompt_template_version=0,
        tools_json=[],
        middleware_json=[],
        description="",
        enabled=True,
        is_default=False,
        sort=0,
    )
    row.id = 1
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


class _FakeTemplateCRUD:
    """替身模板 CRUD：只实现 service 用到的方法，并记录写入。"""

    def __init__(self, db: Any, rows: dict[int, SystemPromptTemplateModel] | None = None) -> None:
        self.db = db
        self.rows: dict[int, SystemPromptTemplateModel] = rows or {1: _template(1)}
        self.created: list[dict[str, Any]] = []
        self.updates: list[tuple[int, dict[str, Any]]] = []
        self.sets: list[tuple[list[int], dict[str, Any]]] = []

    async def get_list(self, query: Any = None, *, name: str | None = None, **kwargs: Any) -> list[SystemPromptTemplateModel]:
        return [row for row in self.rows.values() if name is None or row.name == name]

    async def get_or_404(self, *, id: int, msg: str = "", out_schema: Any = None) -> Any:
        row = self.rows.get(id)
        if row is None:
            raise CustomException(msg=msg)
        return out_schema.model_validate(row) if out_schema else row

    async def create(self, data: dict[str, Any]) -> SystemPromptTemplateModel:
        self.created.append(dict(data))
        row = _template(max(self.rows) + 1, **data)
        self.rows[row.id] = row
        return row

    async def update(self, id: int, payload: dict[str, Any]) -> SystemPromptTemplateModel:
        self.updates.append((id, dict(payload)))
        row = self.rows[id]
        for key, value in payload.items():
            setattr(row, key, value)
        return row

    async def set(self, ids: list[int], **kwargs: Any) -> None:
        self.sets.append((list(ids), dict(kwargs)))
        for id in ids:
            for key, value in kwargs.items():
                setattr(self.rows[id], key, value)


class _FakeAgentCRUD:
    """替身智能体 CRUD：引用查询与下线拦截只读它。"""

    def __init__(self, db: Any, rows: list[SystemAgentConfigModel] | None = None) -> None:
        self.db = db
        self.rows = rows or []

    async def get_list(self, query: Any = None, **kwargs: Any) -> list[SystemAgentConfigModel]:
        return list(self.rows)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """把两个纵切的 CRUD 与装配失效钩子都换成可观测的替身。"""
    templates = _FakeTemplateCRUD(db=object())
    agents = _FakeAgentCRUD(db=object())
    invalidations: list[int] = []
    monkeypatch.setattr(service_module, "SystemPromptTemplateCRUD", lambda db: templates)
    # 引用查询在方法内按需导入：替换源模块的属性即可命中
    monkeypatch.setattr(
        "app.modules.system.agent_config.crud.SystemAgentConfigCRUD",
        lambda db: agents,
    )
    monkeypatch.setattr(
        "app.core.agents.assembly.invalidate_agent_assembly",
        lambda: invalidations.append(1),
    )
    return SimpleNamespace(templates=templates, agents=agents, invalidations=invalidations)


def _create_payload(**overrides: Any) -> SystemPromptTemplateCreateSchema:
    data = {"name": "kb-answer", "template": "你是知识库问答助手。"}
    data.update(overrides)
    return SystemPromptTemplateCreateSchema(**data)


def test_routes_are_registered() -> None:
    """七个接口都挂在 /api/v1/system/prompt-templates 下（含预览与引用查询）。"""
    paths = create_app().openapi()["paths"]
    for path, methods in PROMPT_TEMPLATE_PATHS.items():
        assert path in paths, f"缺少路由：{path}"
        assert methods <= set(paths[path]), f"{path} 的方法不全：{paths[path]}"


def test_preview_renders_with_declared_defaults() -> None:
    """正常模板：按默认值渲染，三类问题都为空。"""
    result = preview_template("请用{{language}}回答。", {"language": "中文"})

    assert result == {"rendered": "请用中文回答。", "undeclared": [], "missing_values": [], "unused": []}


def test_preview_reports_undeclared_placeholder() -> None:
    """正文用了没声明的占位符：不给半成品渲染结果，直接列为硬错误。"""
    result = preview_template("请用{{language}}回答。", {})

    assert result["rendered"] == ""
    assert result["undeclared"] == ["language"]


def test_preview_reports_required_variable_without_value() -> None:
    """声明为必填（null）却没有默认值：装配期一定失败，预览就要说清楚。"""
    result = preview_template("请用{{language}}回答。", {"language": None})

    assert result["rendered"] == ""
    assert result["missing_values"] == ["language"]


def test_preview_reports_unused_variable_but_still_renders() -> None:
    """声明了没用到只提示（多半是删占位符时忘了同步），不影响渲染。"""
    result = preview_template("你是知识库助手。", {"language": "中文"})

    assert result["rendered"] == "你是知识库助手。"
    assert result["unused"] == ["language"]


async def test_create_version_assigns_next_version_as_draft(env: SimpleNamespace) -> None:
    """版本号由服务层分配：已有 v1 就落 v2，且一律是 draft（发布是另一个动作）。"""
    env.templates.rows[2] = _template(2, version=3, status=STATUS_RETIRED)

    result = await SystemPromptTemplateService(db=object()).create_version(data=_create_payload())

    assert env.templates.created[0]["version"] == 4
    assert env.templates.created[0]["status"] == STATUS_DRAFT
    assert result.version == 4
    assert result.status == STATUS_DRAFT


async def test_create_version_starts_at_one_for_new_name(env: SimpleNamespace) -> None:
    """全新的模板名没有历史版本：第一版就是 v1（``max`` 空序列不能炸）。"""
    env.templates.rows = {1: _template(1, name="other")}

    result = await SystemPromptTemplateService(db=object()).create_version(
        data=_create_payload(name="brand-new")
    )

    assert env.templates.created[0]["version"] == 1
    assert result.version == 1


async def test_create_version_rejects_undeclared_placeholder(env: SimpleNamespace) -> None:
    """未声明的占位符先存再炸没有意义：保存时就拦下。"""
    with pytest.raises(CustomException) as excinfo:
        await SystemPromptTemplateService(db=object()).create_version(
            data=_create_payload(template="请用{{language}}回答。")
        )

    assert "language" in excinfo.value.msg
    assert env.templates.created == []


async def test_publish_retires_sibling_active_versions(env: SimpleNamespace) -> None:
    """发布即「唯一发布版」：同名的其它 active 一起降为 retired。"""
    env.templates.rows[1] = _template(1, version=1, status=STATUS_ACTIVE)
    env.templates.rows[2] = _template(2, version=2, status=STATUS_DRAFT)

    result = await SystemPromptTemplateService(db=object()).publish(id=2)

    assert result.status == STATUS_ACTIVE
    assert env.templates.rows[1].status == STATUS_RETIRED
    assert env.templates.sets == [([1], {"status": STATUS_RETIRED})]
    assert env.invalidations == [1], "发布后必须让装配快照过期"


async def test_publish_rejects_retired_version(env: SimpleNamespace) -> None:
    """已下线版本不能复活：要恢复话术就基于它新建一版（历史行不可变）。"""
    env.templates.rows[1] = _template(1, status=STATUS_RETIRED)

    with pytest.raises(CustomException) as excinfo:
        await SystemPromptTemplateService(db=object()).publish(id=1)

    assert "已下线" in excinfo.value.msg
    assert env.templates.updates == []


async def test_retire_rejects_version_pinned_by_agent(env: SimpleNamespace) -> None:
    """被智能体钉住的版本下线会让该智能体装配失败：必须先在配置里改掉引用。"""
    env.agents.rows = [_agent("kb-answer", prompt_template_version=1)]

    with pytest.raises(CustomException) as excinfo:
        await SystemPromptTemplateService(db=object()).retire(id=1)

    assert "钉住" in excinfo.value.msg
    assert "kb-answer" in excinfo.value.msg
    assert env.templates.updates == []


async def test_retire_rejects_last_active_version_with_follower(env: SimpleNamespace) -> None:
    """跟随发布版的智能体只剩这一个 active：下线后它就没有模板可用。"""
    env.agents.rows = [_agent("kb-answer", prompt_template_version=0)]

    with pytest.raises(CustomException) as excinfo:
        await SystemPromptTemplateService(db=object()).retire(id=1)

    assert "唯一的发布版" in excinfo.value.msg
    assert env.templates.updates == []


async def test_retire_succeeds_when_another_active_version_remains(env: SimpleNamespace) -> None:
    """还有别的发布版时允许下线，并让装配快照过期。"""
    env.templates.rows[2] = _template(2, version=2, status=STATUS_ACTIVE)
    env.agents.rows = [_agent("kb-answer", prompt_template_version=0)]

    result = await SystemPromptTemplateService(db=object()).retire(id=1)

    assert result.status == STATUS_RETIRED
    assert env.templates.rows[2].status == STATUS_ACTIVE
    assert env.invalidations == [1]


async def test_retire_rejects_draft_version(env: SimpleNamespace) -> None:
    """只有 active 能下线：草稿从没上线过，下线没有语义。"""
    env.templates.rows[1] = _template(1, status=STATUS_DRAFT)

    with pytest.raises(CustomException) as excinfo:
        await SystemPromptTemplateService(db=object()).retire(id=1)

    assert "只有已发布的版本可以下线" in excinfo.value.msg


async def test_references_include_disabled_rows(env: SimpleNamespace) -> None:
    """引用查询要含停用行：页面得能解释「下线会影响谁」，包括暂时停用的配置。"""
    env.agents.rows = [
        _agent("kb-answer", prompt_template_version=2),
        _agent("kb-answer-off", enabled=False),
        _agent("other", prompt_template_name="other"),
    ]

    result = await SystemPromptTemplateService(db=object()).references(name="kb-answer")

    assert [item.agent_key for item in result] == ["kb-answer", "kb-answer-off"]
    assert all(isinstance(item, SystemPromptTemplateReferenceOutSchema) for item in result)
