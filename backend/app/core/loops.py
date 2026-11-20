"""事件循环工厂：把「能否持久化会话」从启动参数的副作用变成代码保证。

背景两条：

1. psycopg 的**异步**模式在 Windows 上拒绝默认的 ``ProactorEventLoop``（建连即报
   「Psycopg cannot use the 'ProactorEventLoop'」），而 uvicorn 在 win32 上默认就选它；
2. uvicorn 0.36 起不再读全局 policy（``asyncio.set_event_loop_policy()`` 已无效），
   改为在 ``Config`` 里注入 loop factory（``--loop 模块:工厂``）。

所以这里提供一个显式工厂：Windows 取 Selector，其它平台优先 uvloop。启动入口把 ``loop``
指向它即可，不依赖 ``--reload`` / 多 worker 这类「顺带选了另一个循环」的副作用。

走 CLI（``uvicorn app:create_app``）时不会自动带上本工厂，需要显式
``--loop app.core.loops:asyncio_loop_factory``；漏了也不会静默：checkpointer 会降级为
内存版并在启动日志里打一条 error。
"""

import asyncio
import sys


def asyncio_loop_factory(*, use_subprocess: bool = False) -> asyncio.AbstractEventLoop:
    """构造 uvicorn 使用的事件循环：Windows 取 Selector，其它平台优先 uvloop。

    Args:
        use_subprocess: uvicorn 在 reload / 多 worker 时为 True。本工厂对所有启动方式给出
            同一个选择，该参数只为对齐 uvicorn 的调用签名。

    Returns:
        asyncio.AbstractEventLoop: 尚未运行的新事件循环，由 uvicorn 负责驱动。
    """
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop()
    try:
        import uvloop
    except ImportError:  # 没装 uvloop 的部署（如精简镜像）回落到标准库实现
        return asyncio.new_event_loop()
    return uvloop.new_event_loop()


__all__ = ["asyncio_loop_factory"]
