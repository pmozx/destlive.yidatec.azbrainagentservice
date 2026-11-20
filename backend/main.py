import uvicorn

from app.config.setting import settings

if __name__ == "__main__":
    """
    项目启动命令（工作目录为后端根目录 backend/）：
     - 方式一：直接运行 main 文件：python main.py
     - 方式二：使用 uvicorn 启动：uvicorn app:create_app --host <HOST> --port <PORT> --reload
       端口取 env/.env.<环境> 的 PORT（dev=8002、prod=8000），不要在本文件写死

    事件循环用 uvicorn 的默认 ``auto``：Linux 有 uvloop 就用 uvloop，Windows 用平台默认的
    ProactorEventLoop。原本这里为 psycopg 的异步模式强制过 Selector 循环，psycopg 随通用向量层
    删除后（ADR-0005）该约束消失——主驱动 asyncpg 在 Proactor 上可用。依赖里仍有 aiomysql，
    它需要 Selector，因此 **Windows 本地按 PostgreSQL 开发**；MySQL 只在 Linux/Docker 部署使用。
    """
    uvicorn.run(
        "app:create_app",
        host=settings.HOST,
        port=settings.PORT,
        # reload=settings.RELOAD,
        factory=True,
        # log_config=None,
    )
