import uvicorn

from app.config.setting import settings

if __name__ == "__main__":
    """
    项目启动命令（工作目录为后端根目录 backend/）：
     - 方式一：直接运行 main 文件：python main.py
     - 方式二：使用 uvicorn 启动：uvicorn app:create_app --host <HOST> --port <PORT> --reload
       端口取 env/.env.<环境> 的 PORT（dev=8002、prod=8000），不要在本文件写死

    事件循环由应用显式提供（``app/core/loops.py`` 的工厂）：Windows 上 psycopg 的异步模式
    拒绝默认的 ProactorEventLoop，会话持久化会因此降级为内存版。这里的 ``loop=`` 是让
    「能否持久化」由代码保证，而不是靠 ``--reload`` 顺带选出 Selector。

    用 CLI 启动（``uvicorn app:create_app``）时本文件不会参与，需要显式带上
    ``--loop app.core.loops:asyncio_loop_factory``；漏了不会静默——checkpointer 会降级并打 error。
    依赖里仍有 aiomysql，它需要 Selector，因此 **Windows 本地按 PostgreSQL 开发**。
    """
    uvicorn.run(
        "app:create_app",
        host=settings.HOST,
        port=settings.PORT,
        # reload=settings.RELOAD,
        loop="app.core.loops:asyncio_loop_factory",
        factory=True,
        # log_config=None,
    )
