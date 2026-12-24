"""装配快照服务：``GET`` 只读内存，``POST /reload`` 先打标再重建。

为什么不自动重载：装配取数走独立 session，写配置的请求还没提交时重载只会读到旧行（见
``invalidate_agent_assembly`` 的 docstring）。页面保存成功后紧接着发一次 reload，那次请求
自己是一个新事务，读到的才是提交后的行。

两个一致性标记的分工：

- ``consistent`` 只比「键集合」：启用行没有全部变成可用键（含装配失败）就算不一致；
- ``pending_reload`` 管键集合看不出来的滞后：改模板正文、换版本号不会改变键集合，
  只有装配快照的指纹会变——保存后没重载时靠它提示。
"""

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agents import invalidate_model_config_cache
from app.core.agents.assembly import AgentRuntime, get_agent_runtime, invalidate_agent_assembly
from app.core.logger import logger
from app.modules.system.agent_config.crud import SystemAgentConfigCRUD
from app.modules.system.agent_config.model import SystemAgentConfigModel

from .schema import AgentRuntimeOutSchema, AgentRuntimeRowOutSchema


class AgentRuntimeService:
    """管理端的装配视图（不参与问答取图）。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def snapshot(self) -> AgentRuntimeOutSchema:
        """读当前装配快照（不触发重建：页面轮询或首屏都走这条）。"""
        return await self._snapshot(get_agent_runtime())

    async def reload(self) -> AgentRuntimeOutSchema:
        """按当前配置重建全部智能体，并回同一形状。

        先让智能体装配与模型配置快照都过期，再 ``ensure_loaded``：行内容没变时后者会直接
        复用上一版，而管理端点「重载」要按现在库里的模型密钥 / 地址 / 模板重建图。
        """
        runtime = get_agent_runtime()
        invalidate_agent_assembly()
        invalidate_model_config_cache()
        await runtime.ensure_loaded()
        logger.info("管理端触发装配重载：可用={}", list(runtime.report.agent_keys) or "无")
        return await self._snapshot(runtime)

    async def _snapshot(self, runtime: AgentRuntime) -> AgentRuntimeOutSchema:
        """把运行时的装配事实与库里的配置行拼成一个响应。"""
        report = runtime.report
        rows = await self._rows()
        enabled_keys = sorted(row.agent_key for row in rows if row.enabled)
        return AgentRuntimeOutSchema(
            agent_keys=list(report.agent_keys),
            failures=dict(report.failures),
            default_key=report.default_key,
            loaded_at=report.loaded_at,
            fingerprints=dict(report.fingerprints),
            rows=[
                AgentRuntimeRowOutSchema(
                    agent_key=row.agent_key,
                    agent_name=row.agent_name or "",
                    model_config_key=row.model_config_key,
                    prompt_template_name=row.prompt_template_name,
                    prompt_template_version=row.prompt_template_version or 0,
                    enabled=row.enabled,
                    is_default=row.is_default,
                    sort=row.sort,
                    built=row.agent_key in report.agent_keys,
                    failure=report.failures.get(row.agent_key, ""),
                )
                for row in rows
            ],
            consistent=sorted(report.agent_keys) == enabled_keys and not report.failures,
            pending_reload=runtime.stale and report.loaded_at is not None,
        )

    async def _rows(self) -> Sequence[SystemAgentConfigModel]:
        """全部配置行（含停用）：页面要能解释「为什么这个键不在运行时里」。"""
        return await SystemAgentConfigCRUD(self.db).get_list(order_by=[("sort", "asc"), ("id", "asc")])


__all__ = ["AgentRuntimeService"]
