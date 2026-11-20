"""FastAPI 应用装配。

生命周期的 16 个步骤在 ``app/startup.py`` 的步骤表里，这里只留装配：异常出口、两套路由、
健康检查、前端挂载。
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config.path_conf import STATIC_DIR
from app.core.exceptions import handle_exception
from app.core.logger import logger
from app.startup import run_shutdown, run_startup


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """应用生命周期：启动与关停都只按 ``app/startup.py`` 的步骤表执行。

    Args:
        app: FastAPI 传进来的应用实例，本函数不使用（步骤表通过闭包外的模块拿配置）。
    """
    await run_startup()
    yield
    await run_shutdown()


def register_routers(app: FastAPI) -> None:
    """注册管理端路由：业务模块统一由 ``app/api/v1/routers.py`` 的总表挂载。

    Args:
        app: 待装配的应用实例。
    """
    from app.api.v1.routers import API_PREFIX, DOMAIN_CONTROLLERS, api_v1

    app.include_router(api_v1)
    # include_router 只记录占位对象，按总表统计才准确反映已挂载的 controller 数量
    logger.info(
        "已注册业务路由前缀 {}：域 {} 个，controller {} 个",
        API_PREFIX,
        len(DOMAIN_CONTROLLERS),
        sum(len(controllers) for controllers in DOMAIN_CONTROLLERS.values()),
    )


def _access_base_url() -> str:
    """启动日志用的访问基址。

    监听地址与端口一律取配置（``HOST`` / ``PORT``），换端口启动时日志跟着走；监听
    ``0.0.0.0`` / ``::`` 时本机打不开该地址，回显 ``127.0.0.1`` 便于直接点击。
    """
    from app.config.setting import settings

    host = settings.HOST.strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    return f"http://{host}:{settings.PORT}"


def create_app() -> FastAPI:
    """创建并装配应用：异常出口、两套路由（`/api/v1` 与契约 `/v1`）、健康检查与前端挂载。

    Returns:
        FastAPI: 可直接交给 ASGI 服务器的应用实例。
    """
    app = FastAPI(
        title="service_brain_agent",
        description="服务大脑智能体应用",
        version="1.0.0",
        lifespan=lifespan,
    )
    # 统一异常出口：CustomException / 参数校验 / 数据库异常都转成 ResponseSchema，
    # 前端才能拿到可读的 msg（否则一律是 500 Internal Server Error）
    handle_exception(app)
    register_routers(app)
    # 契约 `/v1`（P1 正式接入层）：五头签名 + 幂等 + 审计；路由总表见 app/modules_api/router.py
    from app.modules_api import register_api

    register_api(app)
    base_url = _access_base_url()
    logger.info("==== fastapi 项目启动中 ====")
    logger.info("==== swagger 地址：{}/docs ====", base_url)
    logger.info("==== redoc 地址：{}/redoc ====", base_url)
    logger.info("==== openapi 地址：{}/openapi.json ====", base_url)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """容器健康检查探针：仅验证进程与 HTTP 栈可用，不探测数据库等外部依赖"""
        return {"status": "ok"}

    # 挂载前端构建产物：frontend 执行 npm run build 后输出到 backend/static 目录
    app.frontend("/ui", directory=STATIC_DIR, fallback="index.html")
    logger.info("==== 前端页面地址：{}/ui ====", base_url)

    return app
