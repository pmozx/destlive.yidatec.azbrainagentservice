"""智能体配置服务：一行 = 一套「模型 + 提示词 + 工具」的组合，页面在这里维护它。

三件事只有本层做：

1. **引用有效性在保存时校验**：模型标识必须存在、启用且是对话类型，模板名必须有已发布
   版本（钉选的版本还必须存在且仍 active）。这些错误留在装配期，只会变成「配置看着没
   问题、线上却没有可用智能体」；
2. **默认单例与停用规则**：设默认时清掉其它行的默认标记；停用当前默认行必须在同一请求里
   显式传 ``is_default: false``——不接受「自动接管」，默认智能体是谁得有人说清楚；
3. **保存后让装配快照过期**：写事务还没提交，此时 ``ensure_loaded()`` 只会读到旧行（装配
   取数走独立 session），所以只打标；真正重建由页面紧接着调的
   ``POST /system/agent-runtime/reload`` 完成。
"""

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_schema import PageResultSchema
from app.core.exceptions import CustomException
from app.core.logger import logger
from app.core.query import PageRequest, Query
from app.modules.system.model_config.crud import SystemModelConfigCRUD
from app.modules.system.model_config.model import MODEL_TYPE_CHAT
from app.modules.system.prompt_template.crud import SystemPromptTemplateCRUD
from app.modules.system.prompt_template.model import STATUS_ACTIVE

from .crud import SystemAgentConfigCRUD
from .schema import (
    SystemAgentConfigCreateSchema,
    SystemAgentConfigOutSchema,
    SystemAgentConfigQueryParam,
    SystemAgentConfigUpdateSchema,
)


class SystemAgentConfigService:
    """智能体配置的页面侧服务（口径见模块 docstring）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.crud = SystemAgentConfigCRUD(db)

    # ── 查询 ──────────────────────────────────────────────────────────

    async def page(
        self,
        page: PageRequest,
        search: SystemAgentConfigQueryParam | None = None,
    ) -> PageResultSchema[SystemAgentConfigOutSchema]:
        """分页查询：按排序号升序（与装配侧取数顺序一致，页面看到的顺序就是生效顺序）。

        Args:
            page: 分页与排序请求；没传排序时按排序号、主键升序。
            search: 调用键 / 名称 / 引用 / 启用态筛选，可叠加。
        """
        return await self.crud.page(
            page.with_default_order([("sort", "asc"), ("id", "asc")]),
            query=Query.of(search),
            out_schema=SystemAgentConfigOutSchema,
        )

    async def detail(self, id: int) -> SystemAgentConfigOutSchema:
        """单条详情。

        Args:
            id: 智能体配置的主键。
        """
        return await self.crud.get_or_404(
            id=id,
            msg="智能体配置不存在",
            out_schema=SystemAgentConfigOutSchema,
        )

    # ── 写入 ──────────────────────────────────────────────────────────

    async def create(self, data: SystemAgentConfigCreateSchema) -> SystemAgentConfigOutSchema:
        """新增一套配置：键唯一、默认行互斥、两个引用当场校验。

        Args:
            data: 调用键、模型与模板引用、默认标记与启用态。

        Raises:
            CustomException: 调用键重复、停用行设默认、引用无效，400。
        """
        await self._ensure_key_available(data.agent_key)
        if data.is_default and not data.enabled:
            raise CustomException(
                msg="停用的智能体不能设为默认智能体：先启用，或把默认留给别的智能体",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        await self._check_references(
            model_key=data.model_config_key,
            template_name=data.prompt_template_name,
            template_version=data.prompt_template_version,
        )
        if data.is_default:
            await self._clear_other_defaults()
        obj = await self.crud.create(data)
        self._invalidate_assembly()
        logger.info(
            "新增智能体配置：key={} model={} template={}@v{} default={} enabled={}",
            obj.agent_key,
            obj.model_config_key,
            obj.prompt_template_name,
            obj.prompt_template_version,
            obj.is_default,
            obj.enabled,
        )
        return SystemAgentConfigOutSchema.model_validate(obj)

    async def update(self, id: int, data: SystemAgentConfigUpdateSchema) -> SystemAgentConfigOutSchema:
        """更新配置：键唯一、引用校验（只在相关字段被改时做）、默认与停用规则。

        停用当前默认行时要求同一请求显式带 ``is_default: false``：把「默认是谁」和
        「这行还要不要用」拆成两个动作，避免一次误点留下没有默认智能体的现场。

        Args:
            id: 智能体配置的主键。
            data: 只带要改的字段；引用没变就不重复校验。

        Raises:
            CustomException: 键重复、引用无效、停用默认行却没取消默认，400。
        """
        current = await self.crud.get_or_404(id=id, msg="智能体配置不存在")
        payload = data.model_dump(exclude_unset=True, exclude_none=True)
        new_key = payload.get("agent_key")
        if new_key and new_key != current.agent_key:
            await self._ensure_key_available(new_key, exclude_id=id)
        if any(name in payload for name in ("model_config_key", "prompt_template_name", "prompt_template_version")):
            await self._check_references(
                model_key=payload.get("model_config_key", current.model_config_key),
                template_name=payload.get("prompt_template_name", current.prompt_template_name),
                template_version=payload.get("prompt_template_version", current.prompt_template_version or 0),
            )

        target_enabled = payload.get("enabled", current.enabled)
        target_default = payload.get("is_default", current.is_default)
        if current.is_default and not target_enabled and "is_default" not in payload:
            raise CustomException(
                msg=f"{current.agent_key} 是当前默认智能体，不能直接停用："
                "先把默认切到别的智能体，或在本次请求里显式传 is_default=false",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if target_default and not target_enabled:
            raise CustomException(
                msg="停用的智能体不能设为默认智能体：先启用，或把默认留给别的智能体",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if target_default:
            await self._clear_other_defaults(keep_id=id)

        obj = await self.crud.update(id, payload)
        self._invalidate_assembly()
        logger.info(
            "更新智能体配置：key={} 变更字段={}",
            obj.agent_key,
            ", ".join(sorted(payload)) or "-",
        )
        return SystemAgentConfigOutSchema.model_validate(obj)

    # ── 内部辅助 ──────────────────────────────────────────────────────

    async def _ensure_key_available(self, agent_key: str, *, exclude_id: int | None = None) -> None:
        """调用键唯一：业务按它取图，重名等于随机挑一行。"""
        existing = await self.crud.get(agent_key=agent_key)
        if existing is not None and existing.id != exclude_id:
            raise CustomException(
                msg=f"智能体调用键已存在：{agent_key}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

    async def _clear_other_defaults(self, *, keep_id: int | None = None) -> None:
        """把除 ``keep_id`` 之外的默认标记清掉：默认智能体是同域单例（与模型配置同一约定）。"""
        others = [
            row.id
            for row in await self.crud.get_list(is_default=True)
            if row.is_default and row.id != keep_id and row.id is not None
        ]
        if others:
            await self.crud.set(others, is_default=False)

    async def _check_references(
        self,
        *,
        model_key: str,
        template_name: str,
        template_version: int,
    ) -> None:
        """确认两个引用真的能装配起来（模型行可用、模板有发布版）。"""
        model_row = await SystemModelConfigCRUD(self.db).get_by_config_key(model_key)
        if model_row is None:
            raise CustomException(
                msg=f"引用的模型标识不存在：{model_key}；先在「模型配置」里建好并启用这一行",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if model_row.model_type != MODEL_TYPE_CHAT:
            raise CustomException(
                msg=f"智能体只能引用对话模型：{model_key} 的类型是 {model_row.model_type}，"
                "把该模型配置改成 chat 或换一行",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if not model_row.enabled:
            raise CustomException(
                msg=f"引用的模型已停用：{model_key}；先启用模型，或换一个可用模型",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        versions = await SystemPromptTemplateCRUD(self.db).get_list(name=template_name)
        if not versions:
            raise CustomException(
                msg=f"引用的提示词模板不存在：{template_name}；先在「提示词模板」里新建一个版本",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if not any(row.status == STATUS_ACTIVE for row in versions):
            raise CustomException(
                msg=f"提示词模板 {template_name} 还没有已发布（active）版本，装配时会失败；先发布一个版本",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if template_version > 0:
            pinned = next((row for row in versions if (row.version or 0) == template_version), None)
            if pinned is None:
                raise CustomException(
                    msg=f"提示词模板 {template_name} 没有 v{template_version}；改成 0（跟随发布版）或先建这一版",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if pinned.status != STATUS_ACTIVE:
                raise CustomException(
                    msg=f"提示词模板 {template_name} 的 v{template_version} 当前是 {pinned.status}，"
                    "钉选已下线版本装配会失败；改成 0（跟随发布版）或先发布该版本",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

    @staticmethod
    def _invalidate_assembly() -> None:
        """让装配快照过期（延迟导入：``app.core.agents.assembly`` 反向依赖本模块的同域能力）。"""
        from app.core.agents.assembly import invalidate_agent_assembly

        invalidate_agent_assembly()


__all__ = ["SystemAgentConfigService"]
