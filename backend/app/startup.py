"""启动 / 关停步骤表：生命周期只按表执行，新增能力是在表里加一行。

## 为什么是表

``lifespan`` 原本是 150 行顺序代码，失败语义混着三种代码形状（被调函数自守、现场
``try/except``、裸调用），「哪些步骤有先后依赖」只能靠读注释还原。现在拆成
「一张有序元组 + 一个执行器」：步骤是可枚举的数据，失败之后怎么办由 ``Step.on_error``
决定，``lifespan`` 只剩三行。

## 七条真实的顺序硬约束

其余步骤之间没有依赖，按类别先后排只是为了便于阅读。

1. ``_tracing`` 必须最先——langsmith 带缓存地读 ``LANGSMITH_*``，晚于首次读取就改不动了；
2. ``_pgvector`` 必须早于 ``_tables``——kb 分片表的 ``vector`` 列与 HNSW 索引依赖扩展；
3. ``_pg_trgm`` 必须早于 ``_keyword_index``——中文 GIN 索引用 ``gin_trgm_ops``；
4. ``_tables`` 必须早于关键词索引、审计清理、解析恢复、质检续跑、契约台账、种子数据——都要表先存在；
5. ``_checkpointer`` 必须晚于 ``_tables``（要建会话四表），并早于 ``_agent_assembly``
   （装配时把 checkpointer 交给图）；关停期 ``_release_agents`` 必须早于
   ``_release_checkpointer``（先放掉图引用，再关它持有的池），且两者都早于 ``_close_clients``
   与 ``_dispose_engine``——两个连接池互不接管，先收会话侧能让在途问答先结束；
6. ``_flush_api_logs`` 必须早于 ``_close_clients`` 与 ``_dispose_engine``——连接池一关，
   在途的审计写入就丢了；
7. ``_agent_assembly`` 必须晚于 ``_model_config`` 与 ``_seed_data``——它要读模型装配快照，
   而配置行、模板与智能体行本身是种子导入的；放在种子之前只会装配出「零条目」，
   新库的前几轮问答就全变成「没有可用智能体」。

顺序靠元组位置表达，没有依赖图。挪动位置会让 ``tests/core/test_startup.py`` 的顺序快照
失败，强制改的人回来读这一节。

## 失败语义

``on_error`` 三值，把「失败之后怎么办」从代码形状变成数据：

- ``"self"``：被调函数自己 ``try/except`` 并打过日志了，执行器不再重复报错；
- ``"guard"``：执行器兜住，记 error 后继续下一步——绝大多数辅助能力的正确姿态；
- ``"fatal"``：直接上抛，拒绝启动。只有两处：追踪配置写坏就没必要继续，以及
  ``PREPROCESS_REQUIRED=true`` 却探测不到 LibreOffice。

关停阶段的步骤一律不可中止：进程已经在退出，抛异常没有接收方，还会带走后面的连接释放。
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from app.config.setting import settings
from app.core.logger import logger

StepError = Literal["self", "guard", "fatal"]


@dataclass(frozen=True, slots=True)
class Step:
    """步骤表的一行：名字、动作、失败语义。

    ``name`` 只出现在日志里，要能让人一眼认出是哪项能力；``run`` 无参，开关类条件写在它
    自己的首行——把条件放进表里就会让闭包满天飞。
    """

    name: str
    run: Callable[[], Awaitable[None]]
    on_error: StepError = "guard"


async def _run(steps: Sequence[Step], phase: str, *, abortable: bool) -> None:
    """按表逐个执行步骤，失败按 ``Step.on_error`` 处理。

    Args:
        steps: 有序步骤表，位置即执行顺序。
        phase: 「启动」或「关停」，只用于失败日志的前缀。
        abortable: 是否允许 ``fatal`` 上抛；关停阶段传 False，让连接释放总能跑到。
    """
    for step in steps:
        try:
            await step.run()
        except Exception as exc:
            if abortable and step.on_error == "fatal":
                raise
            if step.on_error == "self":
                # 被调函数的正常失败路径已在内部记过日志，走到这里说明它的兜底漏了
                logger.warning(
                    "⚠️ {}步骤「{}」抛出了未兜住的异常（已跳过）: {}",
                    phase,
                    step.name,
                    exc,
                )
            else:
                logger.error(
                    "❌ {}步骤「{}」失败（已跳过，后续步骤照常）: {}",
                    phase,
                    step.name,
                    exc,
                )


async def _tracing() -> None:
    """把 AI 追踪配置写进 ``LANGSMITH_*`` 环境变量（必须早于任何 LangChain 调用）。"""
    from app.core.observability import configure_tracing

    configure_tracing()


async def _pgvector() -> None:
    """幂等创建 pgvector 扩展；失败不阻断启动，只是分片表跟着建不出来。"""
    from app.core.table_bootstrap import ensure_pgvector_extension

    await ensure_pgvector_extension()


async def _pg_trgm() -> None:
    """幂等创建 pg_trgm 扩展；缺失时检索仍正确，只是退化为顺序扫描。"""
    from app.core.table_bootstrap import ensure_pg_trgm_extension

    await ensure_pg_trgm_extension()


async def _tables() -> None:
    """建出各域缺失的表（kb / system / voice）；单域失败只影响该域的接口。"""
    from app.bootstrap import ensure_all_tables

    created = await ensure_all_tables()
    if created:
        logger.info("==== 表结构初始化完成（本次新建 {} 张）====", len(created))


async def _checkpointer() -> None:
    """建好会话持久化后端；拿不到持久化条件时降级内存版并打 error（步骤自己兜住）。"""
    from app.core.checkpointer import setup_checkpointer

    await setup_checkpointer()


async def _model_config() -> None:
    """预填模型配置内存快照，并按行做一次装配体检。

    嵌入 / 重排序客户端是同步工厂，只能在构造期读快照，所以这里先把表读进来；配置表
    不可用时注册表沿用上一次快照（首次启动则没有任何模型可用，全部调用 503）。体检逐行
    构造对话模型、对嵌入 / 重排序的默认行做静态体检：单行失败只跳过该行，可用清单、
    失败原因与缺默认行的类型由运行时打一行 ``==== 模型装配完成 ====`` 留痕。
    """
    from app.core.agents.model_runtime import get_model_runtime
    from app.core.agents.registry import get_model_config_registry

    registry = get_model_config_registry()
    await registry.ensure_loaded()
    report = await get_model_runtime().ensure_loaded()
    logger.info(
        "==== 模型配置快照就绪（{} 行；对话可用 {} 个；缺默认行={}）====",
        registry.size,
        len(report.model_keys),
        list(report.missing_defaults) or "无",
    )


async def _keyword_index() -> None:
    """幂等补建分片表的中文关键词 GIN 索引（须在分片表建好之后）。"""
    from app.core.table_bootstrap import ensure_keyword_index

    await ensure_keyword_index()


async def _api_log_purge() -> None:
    """清理过期的接口审计日志（表由 system 域 bootstrap 建好）。"""
    from app.modules.system.api_log.service import SystemApiLogService

    purged = await SystemApiLogService.purge_expired()
    logger.info("==== 接口审计日志就绪（启动清理过期记录 {} 条）====", purged)


async def _parse_job_recovery() -> None:
    """把上次进程中断留下的 queued / running 解析任务改判为 failed。

    不改判的话任务会永远停在 running，接口侧再也推不动它。
    """
    from app.modules.kb.parse_job.service import KbParseJobService
    from app.modules_api.base.errors import PARSE_FAILED

    interrupted = await KbParseJobService().reset_unfinished(
        error_code=PARSE_FAILED,
        error_message="进程重启导致解析中断，请重新提交。",
    )
    if interrupted:
        logger.warning("==== 已把 {} 个中断的解析任务改判为失败 ====", interrupted)


async def _voice_qc_recovery() -> None:
    """把上次进程中断留下的未终态语音质检任务按台账断点续跑。"""
    from app.modules.voice.qc_job.runner import resume_unfinished_jobs

    resumed = await resume_unfinished_jobs()
    if resumed:
        logger.warning("==== 已续跑 {} 个中断的语音质检任务 ====", resumed)


async def _mineru_parser() -> None:
    """安装 MinerU 解析器接管 PDF / Office / 图片；未启用时只打一行说明。"""
    from app.core.rag.mineru import install_mineru_parser

    install_mineru_parser()


async def _libreoffice_probe() -> None:
    """探测 LibreOffice（Office → PDF 预处理依赖它）。

    探测不到时默认只告警、Office 文档回退为直解；``PREPROCESS_REQUIRED=true`` 时改为抛错
    拒绝启动。启动期只探测一次，未装 soffice 不会发起子进程。
    """
    if not settings.PREPROCESS_OFFICE_ENABLE:
        return

    from app.core.document import LibreOfficeConverter

    try:
        version = await asyncio.to_thread(LibreOfficeConverter().version)
    except Exception as exc:
        version = None
        logger.error("❌ LibreOffice 检测异常: {}", exc)

    if version:
        logger.info("==== 文档预处理就绪：{} ====", version)
        return

    logger.warning(
        "⚠️ 未检测到 LibreOffice：Office 文档将回退为直解；"
        "需要高保真请安装 LibreOffice 或配置 PREPROCESS_SOFFICE_BIN"
    )
    if settings.PREPROCESS_REQUIRED:
        raise RuntimeError("PREPROCESS_REQUIRED=true，但未检测到可用的 LibreOffice。")


async def _object_storage() -> None:
    """确保对象存储桶存在（页图预览与文档原件都依赖它）。

    建桶走网络，放线程里跑；失败不阻断启动，真正上传时 ``S3ClientError`` 会转成可读错误。
    """
    if not (settings.S3_ENABLE and settings.S3_AUTO_CREATE):
        return

    from app.core.clients import get_s3_client

    await asyncio.to_thread(get_s3_client().ensure_bucket)
    logger.info("==== 对象存储就绪：桶 {} ====", settings.S3_BUCKET)


async def _contract_store() -> None:
    """清理契约 ``/v1`` 的过期 nonce 与幂等台账。

    清理失败不影响防重放与幂等本身：真正校验时台账不可用会以 503 明确拒绝，不会放行。
    """
    from app.modules_api.base import ensure_contract_store

    await ensure_contract_store()


async def _cti_catalog_preload() -> None:
    """非阻塞触发 CTI 目录预加载；触发失败只告警，不阻断启动。

    只投递后台单飞刷新任务、不等待结果：目录快照未就绪时 CTI 匹配返回 503，
    后续请求会继续触发后台刷新。
    """
    try:
        from app.modules.cti.cti_match import catalog

        catalog.schedule_refresh(force=True)
    except Exception as exc:  # noqa: BLE001 预加载只是优化，失败不能拖垮启动
        logger.warning("⚠️ CTI 目录预加载触发失败（不阻断启动）: {}", exc)


async def _seed_data() -> None:
    """按 ``sql/`` 下一张表一个同名 JSON 导入种子数据（表非空则整表跳过）。"""
    if not settings.KB_SEED_ENABLE:
        return

    from app.scripts.initialize import InitializeData

    await InitializeData().init_db()


async def _agent_assembly() -> None:
    """按配置行装配智能体（须在模型装配快照与种子数据之后，步骤自己兜住失败）。

    单条失败只进失败清单并记 error；整批为空时问答链会报「没有可用智能体」——这里不抛错，
    否则一次配置写错会让整个进程起不来。
    """
    from app.core.agents.assembly import get_agent_runtime

    report = await get_agent_runtime().ensure_loaded()
    logger.info(
        "==== 智能体装配就绪（可用 {} 个；默认 {}；失败 {} 个）====",
        len(report.agent_keys),
        report.default_key or "无",
        len(report.failures),
    )


async def _flush_api_logs() -> None:
    """等在途的接口审计写入结束，避免关停瞬间丢日志。"""
    from app.core.router_class import flush_pending_api_logs

    flushed = await flush_pending_api_logs()
    if flushed:
        logger.info("==== 关停前等待 {} 条接口审计日志写入完成 ====", flushed)


async def _release_agents() -> None:
    """清空智能体引用（先于 checkpointer 连接池关闭：在途请求不撞上已关闭的池）。"""
    from app.core.agents.assembly import get_agent_runtime

    await get_agent_runtime().aclose()


async def _release_checkpointer() -> None:
    """释放 checkpointer 连接池（先于业务连接池释放，在途问答先收尾）。"""
    from app.core.checkpointer import teardown_checkpointer

    await teardown_checkpointer()


async def _cancel_cti_catalog_refresh() -> None:
    """取消并等待在途的 CTI 目录刷新任务（须早于出站客户端关闭）。"""
    from app.modules.cti.cti_match import catalog

    await catalog.cancel_inflight_refresh()


async def _close_clients() -> None:
    """关闭进程级单例的 LLM / 向量化出站 HTTP 客户端，并收掉模型运行时的连接池。"""
    from app.core.agents.model_runtime import get_model_runtime
    from app.core.clients import close_clients

    await get_model_runtime().aclose()
    closed = await close_clients()
    if closed:
        logger.info("==== 已关闭 {} 个出站 HTTP 客户端 ====", closed)


async def _dispose_engine() -> None:
    """释放数据库连接池。"""
    from app.core.database import async_engine

    await async_engine.dispose()


# 启动步骤：位置即执行顺序，七条硬约束见模块 docstring
STARTUP_STEPS: tuple[Step, ...] = (
    Step("AI 链路追踪配置", _tracing, "fatal"),
    Step("pgvector 扩展", _pgvector, "self"),
    Step("pg_trgm 扩展", _pg_trgm, "self"),
    Step("表结构", _tables, "self"),
    Step("会话持久化", _checkpointer),
    Step("模型配置与装配", _model_config),
    Step("关键词 GIN 索引", _keyword_index, "self"),
    Step("接口审计过期清理", _api_log_purge),
    Step("中断解析任务改判", _parse_job_recovery),
    Step("中断质检任务续跑", _voice_qc_recovery),
    Step("MinerU 解析器", _mineru_parser),
    Step("LibreOffice 探测", _libreoffice_probe, "fatal"),
    Step("对象存储桶", _object_storage),
    Step("契约 /v1 台账清理", _contract_store),
    Step("CTI 目录预加载", _cti_catalog_preload, "self"),
    Step("种子数据", _seed_data),
    Step("智能体装配", _agent_assembly),
)

# 关停步骤：同样按位置执行，`fatal` 在此无意义（执行器不接受中止）
SHUTDOWN_STEPS: tuple[Step, ...] = (
    Step("在途审计日志落库", _flush_api_logs),
    Step("智能体引用释放", _release_agents),
    Step("会话持久化释放", _release_checkpointer),
    Step("取消 CTI 目录刷新", _cancel_cti_catalog_refresh),
    Step("出站客户端关闭", _close_clients, "self"),
    Step("数据库连接池释放", _dispose_engine),
)


async def run_startup(steps: Sequence[Step] = STARTUP_STEPS) -> None:
    """按表执行启动步骤：``fatal`` 中止启动，其余失败只降级。

    Args:
        steps: 要执行的步骤表，默认是模块里的 ``STARTUP_STEPS``；测试用它注入假表。
    """
    await _run(steps, "启动", abortable=True)


async def run_shutdown(steps: Sequence[Step] = SHUTDOWN_STEPS) -> None:
    """按表执行关停步骤：任何失败都只记日志，保证后面的连接释放总能跑到。

    Args:
        steps: 要执行的步骤表，默认是模块里的 ``SHUTDOWN_STEPS``。
    """
    await _run(steps, "关停", abortable=False)
