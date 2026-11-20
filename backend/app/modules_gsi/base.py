"""GSI 业务库只读访问基类。

GSI 表由 GSI 侧 Flyway 创建与维护，AI 侧只读取、不建表、不写入：

- ``SbpBase`` 使用独立 ``metadata``，与 ``app.core.base_model.MappedBase`` 分离。
  ``app.bootstrap.ensure_all_tables()`` 只登记 AI 自有域（kb / system / voice），
  不会遍历到这里，因此项目启动时不会按模型初始化任何 GSI 表；
- 模型只映射契约允许读取的列（见《01-知识平台与AI接口对接说明-v3》第四、五节），
  不映射 ``password_hash`` 等无关敏感列，查询自然不会把它们带出来；
- ``SbpReadCRUD`` 只是 ``ReadOnlyCRUD`` 的薄子类：查询语义与管理端共用同一份实现，
  且类型上就不存在 create / update / delete（ADR-0002）。
"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncAttrs, AsyncSession
from sqlalchemy.orm import DeclarativeBase

from app.core.base_crud import ReadOnlyCRUD

#: GSI 业务表时间列的展示格式：库里是 ``timestamp(6)``，落库值本身就是业务本地时间
GSI_DATETIME_FMT = "%Y-%m-%d %H:%M:%S"


def format_gsi_datetime(value: datetime | None) -> str | None:
    """GSI 业务表时间原样输出。

    这些列是 ``timestamp(6)`` 且落库值即业务本地时间（表结构文档 §1.9），不能走
    ``app.utils.time_util.format_datetime``——那是给 AI 侧 ``timestamptz`` 用的，
    对已经是本地时间的 naive 值再换算一次会平白多 8 小时。
    """
    return value.strftime(GSI_DATETIME_FMT) if value is not None else None


class SbpBase(AsyncAttrs, DeclarativeBase):
    """GSI 只读模型基类（独立 metadata，不参与启动建表）。"""

    __abstract__ = True


class SbpReadCRUD[ModelType: SbpBase](ReadOnlyCRUD[ModelType]):
    """GSI 表只读数据访问：只声明模型，查询与分页能力全部来自 ``ReadOnlyCRUD``。

    因此只读资源的 CRUD 上不存在 ``create`` / ``update`` / ``delete``——这是类型事实，
    不是约定。
    """

    def __init__(self, db: AsyncSession) -> None:
        """绑定会话；模型由子类的类属性 ``model`` 声明。

        Args:
            db: 异步会话。
        """
        super().__init__(self.model, db)
