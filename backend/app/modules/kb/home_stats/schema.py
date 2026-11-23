"""首页统计 Schema：一次刷新即完整可渲染的只读投影。

首页不是任何一张表的投影，所以这里的形状按**页面区块**组织，而不是按表：

- 顶部指标条：发布单元 / 切片 / 解析任务 / 会话 / 问答指标；
- 趋势与分布：按天写入量、分类 Top N、解析步骤平均耗时；
- 待处理与最近记录：重复治理、待发布产物、最近发布单元、最近会话。

口径约定（页面不再二次换算）：

1. ``publication_total`` **不含已删除**：删除行只是墓碑，算进「知识总量」会让 KPI 虚高；
   看环形图时三段（生效 / 停用 / 已删除）自己加总，与这个分母不是同一口径。
2. ``no_evidence_rate`` 是 0–1 的比率（拒答轮 / 总轮数），页面显示时再乘 100；
   空集记 0，不产生 ``NaN``。
3. ``trend.dates`` 是**业务时区**的连续自然日（``days`` 条，含今天），三个序列与它等长，
   页面按下标直接对齐，不需要再补洞。
"""

from pydantic import BaseModel, Field

from app.core.validator import DateTimeStr


class KbHomeStatsQueryParam(BaseModel):
    """首页统计查询参数。"""

    days: int = Field(default=30, ge=1, le=90, description="趋势与耗时的回溯天数（含今天）")


class KbHomeCategoryOutSchema(BaseModel):
    """分类分布的一段（``其他`` 是 Top N 之外的合计）。"""

    name: str = Field(..., description="分类名（空分类归入「未分类」）")
    value: int = Field(default=0, description="发布单元数（不含已删除）")


class KbHomeParseStepOutSchema(BaseModel):
    """一个解析步骤的平均耗时。"""

    step: str = Field(..., description="步骤口径：preprocess/extract/artifacts/faq/chunk/pages/suggest/persist")
    avg_ms: int = Field(default=0, description="成功记录的平均耗时（毫秒）")


class KbHomeTrendOutSchema(BaseModel):
    """按天趋势：三个序列与 ``dates`` 等长且下标对齐。"""

    dates: list[str] = Field(default_factory=list, description="业务时区自然日（YYYY-MM-DD，含今天）")
    publications: list[int] = Field(default_factory=list, description="当日新增发布单元数")
    chunks: list[int] = Field(default_factory=list, description="当日新增切片数")
    turns: list[int] = Field(default_factory=list, description="当日问答轮数（指标表口径）")


class KbHomeRecentPublicationOutSchema(BaseModel):
    """最近发布单元的一行。"""

    title: str = Field(default="", description="条目标题")
    resource_type: str = Field(default="", description="document/faq")
    status: str = Field(default="", description="active/inactive")
    created_time: DateTimeStr | None = Field(default=None, description="创建时间（业务时区）")


class KbHomeRecentChatOutSchema(BaseModel):
    """最近会话的一行：轮数与最近一轮证据数。"""

    session_id: str = Field(default="", description="会话 ID（chat_session.uuid）")
    title: str = Field(default="", description="会话标题")
    turns: int = Field(default=0, description="该会话的问答轮数")
    evidence: int = Field(default=0, description="最近一轮进入上下文的证据条数")
    last_active_at: DateTimeStr | None = Field(default=None, description="最近活跃时间（业务时区）")


class KbHomeStatsOutSchema(BaseModel):
    """首页统计响应。"""

    generated_at: DateTimeStr = Field(..., description="本次聚合时间（业务时区）")
    days: int = Field(default=30, description="趋势与耗时的回溯天数")

    publication_total: int = Field(default=0, description="发布单元数（不含已删除）")
    publication_active: int = Field(default=0, description="生效发布单元数")
    publication_inactive: int = Field(default=0, description="停用发布单元数")
    publication_deleted: int = Field(default=0, description="已删除发布单元数（墓碑）")

    chunk_total: int = Field(default=0, description="知识切片总数（含已归档）")

    parse_job_total: int = Field(default=0, description="解析任务总数")
    parse_queued: int = Field(default=0, description="排队中的解析任务")
    parse_running: int = Field(default=0, description="执行中的解析任务")
    parse_succeeded: int = Field(default=0, description="解析成功的任务")
    parse_failed: int = Field(default=0, description="解析失败的任务")

    session_total: int = Field(default=0, description="未删除的问答会话数")
    turn_total: int = Field(default=0, description="问答轮数（指标表口径，未删除会话）")
    no_evidence_turns: int = Field(default=0, description="因证据不足拒答的轮数")
    failed_turns: int = Field(default=0, description="生成失败的轮数（error_code 非空）")
    no_evidence_rate: float = Field(default=0.0, description="拒答率（0–1）")
    avg_total_ms: int | None = Field(default=None, description="平均整轮耗时（毫秒，无轮次为 None）")

    dup_pending: int = Field(default=0, description="待治理重复分组数（status=active）")
    pending_publications: int = Field(default=0, description="解析成功但尚未写入知识平台的产物数")

    trend: KbHomeTrendOutSchema = Field(default_factory=KbHomeTrendOutSchema, description="按天趋势")
    categories: list[KbHomeCategoryOutSchema] = Field(default_factory=list, description="分类分布（Top N + 其他）")
    parse_steps: list[KbHomeParseStepOutSchema] = Field(default_factory=list, description="解析步骤平均耗时")
    recent_publications: list[KbHomeRecentPublicationOutSchema] = Field(
        default_factory=list, description="最近创建的发布单元"
    )
    recent_chats: list[KbHomeRecentChatOutSchema] = Field(default_factory=list, description="最近活跃的会话")
