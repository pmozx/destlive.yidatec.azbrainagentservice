"""智能体配置管理端（系统管理 → 智能体配置）：路由登记 + 服务层规则的回归测试。

守住五条（都是「页面能做错、但代码必须拦住」的规则）：

1. **调用键唯一**：业务按键取图，重名等于随机挑一行；
2. **引用当场校验**：模型必须存在、启用且是对话类型；模板必须有已发布版本（钉选版本还得仍 active）；
3. **默认行同域单例**：设默认要清掉其它行的标记；停用的行不能带默认；
4. **停用默认行要显式取消默认**：不接受「自动接管」，否则「默认是谁」会悄悄变；
5. **写完成功就让装配快照过期**：页面紧接着调的 reload 才会按新行重建。

不连数据库：三个 CRUD 都是替身。
"""

from types import SimpleNamespace
from typing import Any

import pytest

from app import create_app
from app.core.exceptions import CustomException
from app.modules.system.agent_config import service as service_module
from app.modules.system.agent_config.model import SystemAgentConfigModel
from app.modules.system.agent_config.schema import (
    SystemAgentConfigCreateSchema,
    SystemAgentConfigUpdateSchema,
)
from app.modules.system.agent_config.service import SystemAgentConfigService

AGENT_CONFIG_PATHS: dict[str, set[str]] = {
    "/api/v1/system/agent-configs/list": {"get"},
    "/api/v1/system/agent-configs/detail/{id}": {"get"},
    "/api/v1/system/agent-configs/create": {"post"},
    "/api/v1/system/agent-configs/update/{id}": {"put"},
}


def _agent(id: int = 1, **overrides: Any) -> SystemAgentConfigModel:
    """一行智能体配置（不落库）：字段全给值，避免直接实例化时取不到 ORM 默认值。"""
    row = SystemAgentConfigModel(
        agent_key="kb-answer",
        agent_name="知识库问答",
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
    row.id = id
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _model_row(**overrides: Any) -> SimpleNamespace:
    """模型配置行（只读替身）：引用校验看的是存在、启用与类型。"""
    data = {"model_config_key": "kb-answer", "model_type": "chat", "enabled": True}
    data.update(overrides)
    return SimpleNamespace(**data)


def _template_row(**overrides: Any) -> SimpleNamespace:
    """模板版本行（只读替身）：引用校验看的是版本号与状态。"""
    data = {"name": "kb-answer", "version": 1, "status": "active"}
    data.update(overrides)
    return SimpleNamespace(**data)


class _FakeAgentCRUD:
    """替身智能体配置 CRUD：只实现 service 用到的方法，并记录写入。"""

    def __init__(self, db: Any, rows: dict[int, SystemAgentConfigModel] | None = None) -> None:
        self.db = db
        self.rows: dict[int, SystemAgentConfigModel] = rows or {1: _agent()}
        self.created: list[dict[str, Any]] = []
        self.updates: list[tuple[int, dict[str, Any]]] = []
        self.sets: list[tuple[list[int], dict[str, Any]]] = []

    async def get(self, query: Any = None, **kwargs: Any) -> SystemAgentConfigModel | None:
        key = kwargs.get("agent_key")
        for row in self.rows.values():
            if key is None or row.agent_key == key:
                return row
        return None

    async def get_list(self, query: Any = None, *, order_by: Any = None, **kwargs: Any) -> list[SystemAgentConfigModel]:
        if kwargs.get("is_default") is True:
            return [row for row in self.rows.values() if row.is_default]
        return list(self.rows.values())

    async def get_or_404(self, *, id: int, msg: str = "", out_schema: Any = None) -> Any:
        row = self.rows.get(id)
        if row is None:
            raise CustomException(msg=msg)
        return out_schema.model_validate(row) if out_schema else row

    async def create(self, data: Any) -> SystemAgentConfigModel:
        payload = data.model_dump() if hasattr(data, "model_dump") else dict(data)
        self.created.append(payload)
        row = _agent(max(self.rows) + 1, **payload)
        self.rows[row.id] = row
        return row

    async def update(self, id: int, payload: dict[str, Any]) -> SystemAgentConfigModel:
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


class _FakeModelCRUD:
    """替身模型配置 CRUD：只按标识取行，并记录被查了几次。"""

    def __init__(self, db: Any, rows: list[SimpleNamespace] | None = None) -> None:
        self.db = db
        self.rows = rows or [_model_row()]
        self.lookups: list[str] = []

    async def get_by_config_key(self, model_config_key: str, *, exclude_id: int | None = None) -> Any:
        self.lookups.append(model_config_key)
        return next((row for row in self.rows if row.model_config_key == model_config_key), None)


class _FakeTemplateCRUD:
    """替身模板 CRUD：按名字取全部版本，并记录被查了几次。"""

    def __init__(self, db: Any, rows: list[SimpleNamespace] | None = None) -> None:
        self.db = db
        self.rows = rows or [_template_row()]
        self.lookups: list[str] = []

    async def get_list(self, query: Any = None, *, name: str | None = None, **kwargs: Any) -> list[SimpleNamespace]:
        self.lookups.append(name or "")
        return [row for row in self.rows if name is None or row.name == name]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """把三个 CRUD 与装配失效钩子换成可观测的替身。"""
    agents = _FakeAgentCRUD(db=object())
    models = _FakeModelCRUD(db=object())
    templates = _FakeTemplateCRUD(db=object())
    invalidations: list[int] = []
    monkeypatch.setattr(service_module, "SystemAgentConfigCRUD", lambda db: agents)
    monkeypatch.setattr(service_module, "SystemModelConfigCRUD", lambda db: models)
    monkeypatch.setattr(service_module, "SystemPromptTemplateCRUD", lambda db: templates)
    monkeypatch.setattr(
        "app.core.agents.assembly.invalidate_agent_assembly",
        lambda: invalidations.append(1),
    )
    return SimpleNamespace(
        agents=agents,
        models=models,
        templates=templates,
        invalidations=invalidations,
    )


def _create_payload(**overrides: Any) -> SystemAgentConfigCreateSchema:
    data = {
        "agent_key": "kb-answer",
        "model_config_key": "kb-answer",
        "prompt_template_name": "kb-answer",
    }
    data.update(overrides)
    return SystemAgentConfigCreateSchema(**data)


def test_routes_are_registered() -> None:
    """四个接口都挂在 /api/v1/system/agent-configs 下（没有 delete：停用即下线）。"""
    paths = create_app().openapi()["paths"]
    for path, methods in AGENT_CONFIG_PATHS.items():
        assert path in paths, f"缺少路由：{path}"
        assert methods <= set(paths[path]), f"{path} 的方法不全：{paths[path]}"
    assert "/api/v1/system/agent-configs/delete" not in paths


async def test_create_rejects_duplicate_agent_key(env: SimpleNamespace) -> None:
    """调用键是业务引用点：重名必须用可读文案拦住，而不是撞数据库唯一索引。"""
    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(data=_create_payload())

    assert "智能体调用键已存在" in excinfo.value.msg
    assert env.agents.created == []


async def test_create_rejects_default_on_disabled_row(env: SimpleNamespace) -> None:
    """停用的行不能当默认：否则默认键指向一个永远不参与装配的配置。"""
    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(
            data=_create_payload(agent_key="kb-answer-2", is_default=True, enabled=False)
        )

    assert "停用的智能体不能设为默认" in excinfo.value.msg


async def test_create_rejects_unknown_model_key(env: SimpleNamespace) -> None:
    """引用不存在的模型：装配期才炸的话，页面会以为「保存成功了」。"""
    env.models.rows = []

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(
            data=_create_payload(agent_key="kb-answer-2", model_config_key="missing")
        )

    assert "模型标识不存在" in excinfo.value.msg
    assert env.agents.created == []


async def test_create_rejects_non_chat_model(env: SimpleNamespace) -> None:
    """嵌入 / 重排序模型不能当对话模型用：装配出来的图一调就报错。"""
    env.models.rows = [_model_row(model_type="embedding")]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(data=_create_payload(agent_key="kb-answer-2"))

    assert "只能引用对话模型" in excinfo.value.msg


async def test_create_rejects_disabled_model(env: SimpleNamespace) -> None:
    """停用的模型配进来，装配期会取不到模型：保存时就拦。"""
    env.models.rows = [_model_row(enabled=False)]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(data=_create_payload(agent_key="kb-answer-2"))

    assert "引用的模型已停用" in excinfo.value.msg


async def test_create_rejects_template_without_active_version(env: SimpleNamespace) -> None:
    """模板只有 draft / retired：装配侧取不到发布版，等于这个智能体一定失败。"""
    env.templates.rows = [_template_row(status="draft")]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(data=_create_payload(agent_key="kb-answer-2"))

    assert "还没有已发布" in excinfo.value.msg


async def test_create_rejects_missing_pinned_version(env: SimpleNamespace) -> None:
    """钉了一个不存在的版本：装配时会报「版本不存在」，保存前就该说清楚。"""
    env.templates.rows = [_template_row(version=1), _template_row(version=3, status="retired")]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(
            data=_create_payload(agent_key="kb-answer-2", prompt_template_version=2)
        )

    assert "没有 v2" in excinfo.value.msg


async def test_create_rejects_pinned_retired_version(env: SimpleNamespace) -> None:
    """钉住已下线的版本：等于把退役的话术重新放上线，装配期必然失败。"""
    env.templates.rows = [_template_row(version=1), _template_row(version=2, status="retired")]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).create(
            data=_create_payload(agent_key="kb-answer-2", prompt_template_version=2)
        )

    assert "钉选已下线版本" in excinfo.value.msg


async def test_create_default_clears_others_and_invalidates(env: SimpleNamespace) -> None:
    """设默认要清掉旧默认，并让装配快照过期（页面随后调 reload 才真正生效）。"""
    env.agents.rows[2] = _agent(2, agent_key="kb-answer-old", is_default=True)

    result = await SystemAgentConfigService(db=object()).create(
        data=_create_payload(agent_key="kb-answer-2", is_default=True)
    )

    assert env.agents.sets == [([2], {"is_default": False})]
    assert env.invalidations == [1]
    assert result.is_default is True


async def test_create_without_default_does_not_touch_others(env: SimpleNamespace) -> None:
    """不设默认就不动别人的默认标记。"""
    env.agents.rows[2] = _agent(2, agent_key="kb-answer-old", is_default=True)

    await SystemAgentConfigService(db=object()).create(data=_create_payload(agent_key="kb-answer-2"))

    assert env.agents.sets == []
    assert env.invalidations == [1]


async def test_update_rejects_duplicate_agent_key(env: SimpleNamespace) -> None:
    """改键同样要唯一：改成一个已存在的键，等于把两条配置合并成随机的一条。"""
    env.agents.rows[2] = _agent(2, agent_key="kb-answer-2")

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).update(
            id=1,
            data=SystemAgentConfigUpdateSchema(agent_key="kb-answer-2"),
        )

    assert "智能体调用键已存在" in excinfo.value.msg
    assert env.agents.updates == []


async def test_update_skips_reference_checks_when_refs_unchanged(env: SimpleNamespace) -> None:
    """只改名不该去查模型与模板：引用没动就不必再校验一遍（也少两次库往返）。"""
    await SystemAgentConfigService(db=object()).update(
        id=1,
        data=SystemAgentConfigUpdateSchema(agent_name="换个名字"),
    )

    assert env.models.lookups == []
    assert env.templates.lookups == []
    assert env.invalidations == [1]


async def test_update_rechecks_references_when_model_changes(env: SimpleNamespace) -> None:
    """换了模型就必须重新校验引用（新模型可能不存在 / 已停用 / 不是对话类型）。"""
    env.models.rows = [_model_row(), _model_row(model_config_key="kb-answer-v2", enabled=False)]

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).update(
            id=1,
            data=SystemAgentConfigUpdateSchema(model_config_key="kb-answer-v2"),
        )

    assert "引用的模型已停用" in excinfo.value.msg


async def test_update_rejects_disabling_default_without_clearing_the_flag(env: SimpleNamespace) -> None:
    """停用默认行必须显式取消默认：否则库里留下「停用了却还是默认」的矛盾状态。"""
    env.agents.rows[1] = _agent(is_default=True)

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).update(
            id=1,
            data=SystemAgentConfigUpdateSchema(enabled=False),
        )

    assert "不能直接停用" in excinfo.value.msg
    assert env.agents.updates == []


async def test_update_allows_disabling_default_with_explicit_clear(env: SimpleNamespace) -> None:
    """同一请求里显式取消默认就允许停用（相当于「先把默认切走」）。"""
    env.agents.rows[1] = _agent(is_default=True)

    result = await SystemAgentConfigService(db=object()).update(
        id=1,
        data=SystemAgentConfigUpdateSchema(enabled=False, is_default=False),
    )

    assert result.enabled is False
    assert result.is_default is False
    assert env.invalidations == [1]


async def test_update_setting_default_clears_others_with_keep_id(env: SimpleNamespace) -> None:
    """设默认时清掉其它行、但保留自己：keep_id 就是本条配置的 id。"""
    env.agents.rows[2] = _agent(2, agent_key="kb-answer-old", is_default=True)

    result = await SystemAgentConfigService(db=object()).update(
        id=1,
        data=SystemAgentConfigUpdateSchema(is_default=True),
    )

    assert result.is_default is True
    assert env.agents.sets == [([2], {"is_default": False})]


async def test_update_rejects_default_on_disabled_row(env: SimpleNamespace) -> None:
    """把已停用的行设为默认同样要拦下来。"""
    env.agents.rows[1] = _agent(enabled=False)

    with pytest.raises(CustomException) as excinfo:
        await SystemAgentConfigService(db=object()).update(
            id=1,
            data=SystemAgentConfigUpdateSchema(is_default=True),
        )

    assert "停用的智能体不能设为默认" in excinfo.value.msg
