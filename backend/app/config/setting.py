import os
from typing import Final, Optional, Dict
from urllib.parse import quote_plus, urlsplit

from dotenv import dotenv_values
from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import Field, computed_field, model_validator
from app.config.path_conf import ENV_DIR, BASE_ENV_FILE
from app.common.enums import DatabaseTypeEnum

"""
应用配置模块
实现类似 Spring Boot profiles 的环境配置机制：
1. 优先读取操作系统环境变量 ENVIRONMENT
2. 其次读取 env/.env 文件中的 ENVIRONMENT
3. 以上均未配置时，默认使用 dev 环境
最终加载对应的 env/.env.{environment} 环境配置文件
"""
_ENVIRONMENT_KEY:Final[str] = "ENVIRONMENT"
_DEFAULT_ENVIRONMENT:Final[str] = "dev"

def _get_environment() -> str:
    """
    解析当前运行环境名。
    优先级：操作系统环境变量 > env/.env 文件 > 默认 dev 环境
    :return: 环境名（dev/prod）
    """
    environment = os.environ.get(_ENVIRONMENT_KEY)
    if not environment:
        base_config: Dict[str, Optional[str]] = dotenv_values(BASE_ENV_FILE)
        environment = base_config.get(_ENVIRONMENT_KEY)
    return environment or _DEFAULT_ENVIRONMENT

def _get_env_file() -> Path:
    """
    确定当前运行环境并返回对应的环境配置文件路径。

    优先级：操作系统环境变量 > env/.env 文件 > 默认 dev 环境
    :return: 环境配置文件路径
    """
    # 1~3. 解析环境名（环境变量 > env/.env > 默认 dev）
    environment = _get_environment()

    # 拼接环境配置文件路径：env/.env.{environment}
    env_file = ENV_DIR / f".env.{environment}"

    if not env_file.exists():
        raise FileNotFoundError(
            f"环境配置文件不存在: {env_file}\n"
            f"当前环境: ENVIRONMENT={environment}\n"
            f"请在 env/ 目录下创建 .env.{environment} 文件"
        )

    return env_file


class Settings(BaseSettings):
    """
    应用配置（类似 Spring Boot 的 application.yml）
    所有配置项从 env/.env.{environment} 文件中加载
    """
    model_config = {
        "env_file": _get_env_file(),
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        # 校验失败时不要把整个配置字典（含数据库密码、API Key）打进异常信息
        "hide_input_in_errors": True,
    }

    # ==================== 应用配置 ====================
    ENVIRONMENT: str = Field(default=_get_environment(), description="当前运行环境：dev/prod（prod 不回显异常细节）")
    TITLE: str = Field(default="service_brain_agent", description="应用标题")
    DESCRIPTION: str = Field(default="服务大脑智能体应用", description="应用描述")
    VERSION: str = Field(default="1.0.0", description="应用版本")

    DEBUG: bool = Field(default=True, description="是否开启调试模式")
    # 展示时区：库内 timestamptz 一律按 UTC 存，接口输出前统一换算到该时区再格式化，
    # 否则页面把 UTC 墙上时间当本地时间显示（北京时间会差 8 小时）
    TIMEZONE: str = Field(default="Asia/Shanghai", description="接口时间输出与入参解析使用的业务时区（IANA 名）")

    # ==================== 服务配置 ====================
    HOST: str = Field(default="0.0.0.0", description="服务监听地址")
    PORT: int = Field(default=8000, description="服务监听端口")
    RELOAD: bool = Field(default=True, description="是否开启热重载")

    # ==================== 数据库配置 ====================
    # 下列默认值仅用于 env 文件缺项时的兜底，实际取值以 env/.env.<env> 为准；
    # 端口口径：39990 是宿主发布端口，容器内按容器名直连仍是 5432
    DATABASE_TYPE: str = Field(default=DatabaseTypeEnum.POSTGRES.value, description="数据库类型：postgres/mysql/sqlite")
    DATABASE_HOST: str = Field(default="localhost", description="数据库主机地址")
    DATABASE_PORT: int = Field(default=5432, description="数据库端口")
    DATABASE_USER: str = Field(default="postgres", description="数据库用户名")
    DATABASE_PASSWORD: str = Field(default="", description="数据库密码（**只从 env 读取**，源码不留默认值）")
    DATABASE_NAME: str = Field(default="service_brain", description="数据库名称")
    DATABASE_ECHO: bool = Field(default=False, description="是否输出 SQL 日志")

    # ---- 会话持久化（LangGraph checkpointer）----
    # 它与业务库同源（同一 DSN），但走 psycopg 连接池，与 asyncpg 业务池各管各的。
    # 关掉开关即退化为内存版：多轮照常答，重启或多副本会丢历史。
    AGENT_CHECKPOINT_ENABLE: bool = Field(
        default=True, description="是否接入 PostgreSQL checkpointer 持久化会话；关闭则退化为进程内存版"
    )
    AGENT_CHECKPOINT_POOL_SIZE: int = Field(
        default=4, description="checkpointer 连接池上限；会话读写都是短事务，调大只会和业务请求抢连接数"
    )
    AGENT_CHECKPOINT_TIMEOUT: float = Field(
        default=10.0, description="checkpointer 建连等待上限（秒）；库不可达时不该让启动卡半分钟"
    )

    # ==================== 向量配置（kb 分片表 embedding 列） ====================
    VECTOR_DIM: int = Field(default=1024, description="向量维度，须与 embedding 模型输出一致（bge-m3 为 1024）")

    # ==================== 模型服务集成配置（LLM / Embedding / Rerank / ASR，两个集成域共用） ====================
    # 各类模型（对话 / 嵌入 / 重排序 / 语音识别）的地址 / 密钥 / 模型名 / 调优参数**只在配置表** ``sbp_ai_system_model_config`` 里维护
    # （页面可改、启动种子补齐），环境变量不再承载任何模型配置（ADR-0009）：
    # - 对话模型按场景行 ``sbp_ai_system_agent_config.model_config_key`` 引用；
    # - 嵌入 / 重排序 / 语音识别各取该类型 ``is_default`` 的那一行；
    # - 缺行或行不可构造时调用返回可读 503，不静默降级。

    # ---- 模型配置表（sbp_ai_system_model_config）----
    LLM_CONFIG_CACHE_TTL: float = Field(
        default=60.0, description="模型配置表进程内快照的刷新间隔（秒）；0 表示每次取档案都重新查表"
    )

    # ---- AI 链路追踪（LangSmith）：只做观测，不改编排与 SSE 帧序（规范 4.7 L24/L25）----
    # 开关与脱敏都按环境给：开发环境默认开、并对正文强脱敏；其他环境默认关。
    # 注意：这些值在启动期由 app.core.observability.configure_tracing 写入 LANGSMITH_*，
    # 必须在进程首次调用 LangChain 之前完成（langsmith 读取环境变量带缓存）。
    AI_TRACE_ENABLE: bool = Field(default=False, description="是否把问答链路上报 LangSmith；关闭时零上报、零开销")
    AI_TRACE_PROJECT: str = Field(default="service-brain-agent", description="LangSmith 项目名（多环境共用一个 Key 时建议带环境后缀）")
    AI_TRACE_ENDPOINT: str = Field(default="", description="LangSmith 地址；留空用官方 SaaS 默认，自建/私有化时覆盖")
    AI_TRACE_API_KEY: str = Field(default="", description="LangSmith API Key（密钥，仅写 env；留空则追踪失败关闭，不会静默半开）")
    AI_TRACE_MASK_CONTENT: bool = Field(
        default=True,
        description="是否隐藏上送内容（问题/检索切片/回答/提示词）；true 只留 run 树、耗时、token 与数值口径",
    )

    # ==================== 检索配置（#07 关键词 + 自然语言） ====================
    SEARCH_INDEX_AUTO_CREATE: bool = Field(
        default=True,
        description="启动期幂等补建分片表关键词 GIN 索引；大表建议关闭，改用知识平台运维说明 §6.4 的 CREATE INDEX CONCURRENTLY 人工建",
    )
    SEARCH_KEYWORD_CANDIDATE_MAX: int = Field(
        default=200, description="关键词检索 SQL 候选上限（应用层打分排序后再截断到契约 limit）"
    )
    SEARCH_VECTOR_CANDIDATE_MAX: int = Field(
        default=200, description="向量检索候选上限（HNSW 粗排窗口，融合精排前截断）"
    )
    SEARCH_RRF_K: int = Field(
        default=60,
        description="RRF 融合平滑常数 k：单通道得分 1/(k+rank)，越大越弱化头部差异（Google 论文经验值 60）",
    )
    SEARCH_RERANK_WINDOW: int = Field(
        default=10,
        description=(
            "重排序窗口：融合后送入精排的候选上限（超出按融合序截断），同时是该通道的返回条数上限。"
            "CPU 上 bge-reranker 与条数严格线性（1 条 1.6s / 3 条 3.2s / 6 条 6.1s / 10 条 9.9s，"
            "正文 500 字符）：窗口 10 需要 SEARCH_RERANK_TIMEOUT 同步放宽到 12s，否则会稳定超时降级；"
            "给到 20 则必然耗尽预算，等于白付一次尾段耗时"
        ),
    )
    SEARCH_BROAD_QUERY_MAX_CHARS: int = Field(
        default=4,
        description=(
            "短关键词查询判定长度（字符）：单 token 且不超过该长度视为宽泛枚举查询，"
            "改走关键词/标题优先通道，不经精排相对闸门裁掉标题命中文档"
        ),
    )
    SEARCH_BROAD_PER_PUBLICATION: int = Field(
        default=1,
        description="宽泛查询每个发布单元保留的片段数：默认 1 片，让有限证据位覆盖更多知识文档",
    )
    SEARCH_RERANK_DOC_CHARS: int = Field(
        default=500,
        description="送精排的单条正文字符上限（标题不截断）；实测 800→500 字符可省约 25% 耗时且不影响排序",
    )
    SEARCH_RERANK_TIMEOUT: float = Field(
        default=12.0,
        description="检索链路的精排尾段预算（秒）：超时即降级为 RRF 融合序，不让调用方白等 RERANK_TIMEOUT",
    )
    SEARCH_MAX_PER_PUBLICATION: int = Field(
        default=3,
        description="融合精排后同一发布单元最多保留的切片数：提升引用多样性，避免一份文档占满全部证据位",
    )
    SEARCH_HNSW_EF_SEARCH: int = Field(
        default=100,
        description=(
            "查询期 hnsw.ef_search（SET LOCAL，不常驻）：授权 + 租户 + 状态过滤很重，"
            "默认 40 的候选集常被过滤光，100 给迭代扫描留出继续找的余量"
        ),
    )
    SEARCH_HNSW_ITERATIVE_SCAN: str = Field(
        default="relaxed_order",
        description=(
            "查询期 hnsw.iterative_scan（pgvector >=0.8）：off / relaxed_order / strict_order。"
            "relaxed_order 在重过滤下继续扫描直到凑够结果；旧版本不支持时自动降级并告警"
        ),
    )
    PARSE_THREAD_POOL_SIZE: int = Field(default=4, description="文档解析线程池并发（CPU/IO 密集，建议不超过逻辑核数）")
    PARSE_CHUNK_SIZE: int = Field(default=800, description="默认分片长度（字符数）")
    PARSE_CHUNK_OVERLAP: int = Field(default=120, description="默认相邻分片重叠字符数，须小于分片长度")
    PARSE_CHUNK_MIN: int = Field(
        default=120,
        description="分片最小长度（字符数）：末片低于该值并回前一片，避免短残片占一条 seq；取值不超过 PARSE_CHUNK_SIZE",
    )
    PARSE_CHUNK_OVERRIDES: dict[str, dict[str, int]] = Field(
        default_factory=dict,
        description=(
            "按资源类型覆盖切片参数（JSON 对象，如 {\"faq\": {\"size\": 400, \"overlap\": 0, \"min\": 80}}）；"
            "缺省键沿用 PARSE_CHUNK_* 全局值。只影响新切片，不触发存量重切"
        ),
    )
    PARSE_FAQ_MAX_CHARS: int = Field(
        default=20000,
        description=(
            "FAQ 分段抽取的单段正文上限（字符数）：按页边界切段，段间重叠 1 页。段大小管输入"
            "（上下文、时延、费用），与输出上限解耦——模型变强不会自动让一次调用值得塞更多正文"
        ),
    )
    PARSE_FAQ_MAX_TOKENS: int = Field(
        default=16384,
        description=(
            "FAQ 输出的兜底上限（仅在 parse-faq 引用的模型行未写 max_tokens 时生效）："
            "行值永远优先；放在内置默认层是为了能被行覆盖，而不是钉死在场景层"
        ),
    )
    PARSE_FAQ_CONCURRENCY: int = Field(
        default=3,
        ge=1,
        description=(
            "FAQ 分段抽取的同时在飞段数：1 即回退串行（排障用）。并发只改调度——"
            "产物按段号合并、进度按已完成段数推进，同一输入两次运行的顺序一致"
        ),
    )
    PARSE_FAQ_TIMEOUT: float = Field(
        default=300.0,
        description="FAQ 提取调用模型的整体预算（秒）：流式响应的读超时会被每片数据重置，没有总预算就会无限期挂着",
    )
    PARSE_SUGGEST_TIMEOUT: float = Field(
        default=60.0,
        description="建议元数据调用模型的整体预算（秒）：失败只降级为规则推导，不该拖住整份解析",
    )
    PARSE_SUGGEST_SAMPLE_CHARS: int = Field(
        default=30000,
        description=(
            "建议元数据送给模型的正文采样预算（字符数）：按「标题 + 每节首段、头尾优先」结构采样，"
            "而不是砍掉开头之外的部分；超出预算只记日志，不产出用户告警"
        ),
    )
    PARSE_STEP_STALL_SECONDS: float = Field(
        default=1800.0,
        description=(
            "流水线单步无进展多久判定为卡死（秒，默认 30 分钟）：进程还在但上游连接半死时，"
            "任务会永远停在某一步，页面读取详情时据此改判失败并允许从该步重跑"
        ),
    )
    QC_STEP_STALL_SECONDS: float = Field(
        default=1800.0,
        description=(
            "语音质检单步无进展多久判定为超时（秒，默认 30 分钟）：看门狗据此扫描 running "
            "步骤并改判任务失败（JOB_TIMEOUT），查询任务状态时惰性触发"
        ),
    )
    PARSE_MAX_FILE_BYTES: int = Field(
        default=200 * 1024 * 1024,
        description=(
            "单文件解析上限（字节，默认 200MB，与第三方解析服务的单文件上限对齐）："
            "声明大小与实拉字节都要校验，超限按 413 拒绝"
        ),
    )
    PARSE_MAX_DOC_PAGES: int = Field(
        default=300,
        description="单任务页数上限：解析完成后按实际页数判定，超出即任务失败并提示拆分（不静默截断）",
    )
    PARSE_MAX_DOC_CHARS: int = Field(
        default=500_000,
        description="单任务正文字符上限：解析完成后判定，超出即任务失败并提示拆分（不静默截断）",
    )
    PARSE_MAX_INFLIGHT_SUBMITS: int = Field(
        default=2,
        description=(
            "同时受理（校验 + 拉原件 + 建任务行）的上限：满额立刻 429 + Retry-After，不排队——"
            "受理段含一次外部下载，排队只会把积压藏进连接池，调用方等不到可重试信号"
        ),
    )
    DOWNLOAD_TIMEOUT_SECONDS: float = Field(
        default=30.0,
        description="拉取 file_url 的读超时（秒）：大文件走慢链路时调大，超时按地址不可读回 400",
    )
    VOICE_QC_MAX_RECORDING_BYTES: int = Field(
        default=200 * 1024 * 1024,
        description=(
            "语音质检录音体积上限（字节，默认 200MB）：声明大小与实拉字节任一超限都按 "
            "AUDIO_TOO_LARGE 失败，不把超大录音落盘或送 ASR"
        ),
    )
    VOICE_QC_MAX_RECORDING_SECONDS: int = Field(
        default=7200,
        description=(
            "语音质检录音时长上限（秒，默认 2 小时）：任务录音 duration_sec 超过该值时"
            "在下载前直接按 AUDIO_TOO_LARGE 失败"
        ),
    )
    QC_ASR_CONCURRENCY: int = Field(
        default=2,
        ge=1,
        description=(
            "语音质检录音处理进程内并发闸门（默认 2）：下载与语音转写共用，控制同时在途的"
            "录音拉取与 ASR 调用数量"
        ),
    )

    # ---- 解析页图预览（#02 result.pages，T2.4）----
    # 仅 PDF 能被本地光栅化；Office/图片等仍返回 []，不伪造图像 URL。
    # 页图上传对象存储，image_url 是预签名 GET URL（地址与凭据见 S3_*），不再落本地、不再自建预览路由。
    # 解析阶段只预渲染前 EAGER_PAGES 页（首屏与人工核对够用），后面的页由管理端按需接口单页渲染，
    # 写同一套对象键，所以「没预渲染」不等于「看不了」。
    PARSE_PREVIEW_ENABLE: bool = Field(
        default=True,
        description="是否渲染 PDF 页图并返回预签名预览 URL；S3_ENABLE=false 时整项退化为返回 []",
    )
    PARSE_PREVIEW_EAGER_PAGES: int = Field(
        default=10,
        description="解析时预渲染的页数（前 N 页）；0 表示不预渲染。其余页由管理端按需接口按页渲染，不是能力上限",
    )
    PARSE_PREVIEW_SCALE: float = Field(default=2.0, description="页图缩放倍率（1.0≈72dpi，2.0≈144dpi）")
    PARSE_PREVIEW_TTL_SECONDS: int = Field(
        default=604800,
        description="页图预签名 URL 有效期（秒），默认 7 天；每次投影响应都按该值重签",
    )

    # ---- 文档预处理（流水线第一步：Office 高保真转 PDF、文本编码归一）----
    # Office 转换走 LibreOffice 无头子进程（参数见 core/document/converter.py）；
    # 全部带默认值，未配置时行为与接入前一致（总开关打开但环境无 soffice 时回退直解）。
    PREPROCESS_ENABLE: bool = Field(
        default=True, description="是否启用文档预处理步骤；false 时按原始文件直接解析（完全回到接入前行为）"
    )
    PREPROCESS_OFFICE_ENABLE: bool = Field(default=True, description="是否用 LibreOffice 把 Office 文档转成 PDF")
    PREPROCESS_SOFFICE_BIN: str = Field(
        default="",
        description="soffice 可执行文件路径；留空依次探测 PATH 上的 soffice/libreoffice 与常见安装路径",
    )
    PREPROCESS_TIMEOUT_SECONDS: float = Field(
        default=600.0, description="单个文档转换超时（秒）；超时杀进程树并按 504 语义失败"
    )
    PREPROCESS_MAX_CONCURRENCY: int = Field(
        default=1, description="LibreOffice 转换并发上限（进程级共享）；单实例峰值约 200–600MB，建议 1–2"
    )
    PREPROCESS_MAX_PDF_BYTES: int = Field(
        default=50 * 1024 * 1024, description="转换后 PDF 大小告警阈值（字节，只告警不中断）"
    )
    PREPROCESS_EXCEL_SINGLE_PAGE: bool = Field(
        default=True,
        description="Excel 转 PDF 时每张工作表压成单页（SinglePageSheets，LO 7.2+），保证宽高一致",
    )
    PREPROCESS_OFFICE_FALLBACK: bool = Field(
        default=True,
        description="Office 转换失败时是否回退为按原文件解析；加密文档仍直接失败（不降级）",
    )
    PREPROCESS_KEEP_ARTIFACT: bool = Field(
        default=True, description="是否把归一化后的 PDF 归档到对象存储（parse-normalized/，依赖 S3_ENABLE）"
    )
    PREPROCESS_PROFILE_DIR: str = Field(
        default="", description="LibreOffice profile 根目录；留空用系统临时目录（每次转换仍建独立子目录）"
    )
    PREPROCESS_REQUIRED: bool = Field(
        default=False, description="启动自检：开启时检测不到 LibreOffice 直接拒绝启动（生产建议开启）"
    )

    # ==================== AI 问答检索生成策略（kb 域：/v1 检索 + 问答、/kb/chat 管理端） ====================
    # 检索与生成的「策略」参数收口在这里，换模型无需改代码（模型连接与调优参数见配置表，ADR-0009）。
    # KB_LLM_TIMEOUT / KB_LLM_FIRST_TOKEN_TIMEOUT / KB_CHAT_STREAM_* 由 /kb/chat/ask/stream 消费；
    # KB_RETRIEVE_TOP_K / KB_FOLLOWUP_COUNT 仍为零引用（检索层用自己的窗口），保留为口径基线。
    KB_RETRIEVE_TOP_K: int = Field(default=20, description="向量召回候选条数（精排前的粗排窗口）")
    KB_RETRIEVE_MIN_SCORE: float = Field(default=0.2, description="向量召回余弦相似度下限（1-距离）")
    KB_RERANK_TOP_N: int = Field(default=8, description="精排后保留条数（拼上下文的上限）")
    KB_RERANK_BROAD_TOP_N: int = Field(
        default=20,
        description="短关键词/枚举类提问的证据条数上限：覆盖更多标题命中知识，避免宽泛问题只引用单篇",
    )
    KB_RERANK_MIN_SCORE: float = Field(
        default=0.3,
        description="精排相关度绝对下限（0–1）：低于它判为无证据；同时作为逐条命中的保留下限。重排序服务不可用时该闸门跳过",
    )
    KB_RERANK_RELATIVE_RATIO: float = Field(
        default=0.6, description="精排相对闸门：低于 top1 相关度该比例的命中被丢弃（必须在 0–1 空间，logit 乘比例会反向）"
    )
    KB_GRADE_MIN_CHUNKS: int = Field(default=1, description="命中条数下限，低于该值直接拒答")
    KB_GRADE_JUDGE_ENABLE: bool = Field(
        default=False,
        description=(
            "精排生效结果在灰区时是否二判“资料是否足以回答”；默认关闭（多一次模型调用就多一次延迟与费用），"
            "按环境开启。精排跳过/降级时分数是 RRF 相对分（top1 恒为 1.0），问答固定对降级结果做二判，不受此开关控制"
        ),
    )
    KB_GRADE_JUDGE_TOP_SCORE: float = Field(
        default=0.55, description="二判触发门限：最高相关度低于它才让模型判一次，高于它直接回答（省一次调用）"
    )
    KB_GRADE_JUDGE_TIMEOUT: float = Field(
        default=8.0, description="二判超时（秒）；超时/上游异常/解析失败一律按「资料够答」处理，绝不因质检异常而拒答"
    )
    KB_CONTEXT_MAX_CHARS: int = Field(
        default=8000,
        description="拼给模型的知识片段总字符上限（默认 8000，可完整容纳 8 条约 800 字切片及其标题）",
    )
    KB_SNIPPET_CHARS: int = Field(default=160, description="引用来源摘要片段长度")
    KB_HISTORY_TURNS: int = Field(default=6, description="带入多轮上下文的历史消息条数")
    KB_HISTORY_MAX_CHARS: int = Field(
        default=3000,
        description="历史正文字符总预算（从最新往旧累计，超出即停）：只按条数裁时一条超长回答就能挤出本轮证据",
    )
    KB_LLM_TIMEOUT: float = Field(default=90.0, description="单轮回答总预算（秒）：覆盖检索 + 生成 + 落库")
    KB_CHAT_SYNC_BUDGET_SECONDS: float = Field(
        default=55.0,
        description=(
            "同步问答整轮预算（秒，须低于调用方 GSI 的 60s）：进入 #12 起计时，覆盖检索 + 无证据判定 + 生成三段，"
            "耗尽即取消在途调用按既有内部错误收敛；流式仍用 KB_LLM_TIMEOUT，落库不占预算"
        ),
    )
    KB_LLM_FIRST_TOKEN_TIMEOUT: float = Field(default=15.0, description="首 token 超时（秒），超时转错误帧而不是无限等待")
    KB_CHAT_STREAM_IDLE_TIMEOUT: float = Field(
        default=30.0, description="SSE 流式生成的空闲超时（秒）：两片之间超过它即判超时并发 error 帧"
    )
    KB_CHAT_STREAM_PING_INTERVAL: float = Field(
        default=15.0, description="SSE 心跳间隔（秒）：任何阶段空闲超过它发一次 ping 帧，防网关空闲断连"
    )
    KB_FOLLOWUP_COUNT: int = Field(default=3, description="问题拓展条数")

    # ---- 重复治理（#16–#19）----
    DUP_MAX_SCOPE_ITEMS: int = Field(
        default=1000,
        description="单次治理请求 scope.resources / scope.drafts 各自的上限，超限按 413 拒绝（不静默截断）",
    )

    # ---- 集成期知识空间（文档上传 → 线程池解析 → 分片入库）----
    KB_SEED_ENABLE: bool = Field(
        default=True, description="启动时导入 sql/ 下的种子数据（一张表一个同名 JSON，表非空则整表跳过）"
    )
    SPACE_UPLOAD_MAX_FILES: int = Field(default=10, description="单次批量上传文档数上限")
    SPACE_UPLOAD_MAX_SIZE_MB: int = Field(default=50, description="单个文档大小上限（MB），超限逐份报错不回滚整批")

    # ---- MinerU 文档解析（私有化部署 V1 /v1/tasks + 可选公网 mineru.net 兜底）----
    # 只处理二进制/版面类文档（PDF / Office / 图片）；纯文本与 HTML 仍走内置解析器。
    # 主路径仍强制私有化地址；公网 mineru.net 仅在显式开启兜底时作为备用。
    MINERU_ENABLE: bool = Field(default=True, description="是否用 MinerU 接管 PDF/Office/图片解析")
    MINERU_BASE_URL: str = Field(default="", description="私有化 MinerU V1 API 根地址（如 http://<解析机>:8000）")
    MINERU_API_KEY: str = Field(default="", description="私有化 MinerU 服务鉴权 key（对应 api-server --api-key，可留空）")
    MINERU_TIER: str = Field(default="basic", description="解析档位：flash / basic / standard / advanced")
    MINERU_OCR_MODE: str = Field(default="auto", description="OCR 模式：auto / txt / ocr")
    MINERU_TIMEOUT: int = Field(default=1800, description="解析总超时（秒）；超时会联动取消远端任务")
    MINERU_MAX_CONCURRENCY: int = Field(default=1, description="客户端在途解析并发上限（单卡/CPU 建议 1）")
    MINERU_FALLBACK_ENABLE: bool = Field(
        default=False,
        description="私有化 MinerU 发生资源/临时故障时是否允许兜底到 mineru.net 公网服务（默认关闭，需显式开启并配置 token）",
    )
    MINERU_FALLBACK_BASE_URL: str = Field(
        default="https://mineru.net/api/v4",
        description="公网 MinerU v4 API 根地址（只允许 https://mineru.net 域名）",
    )
    MINERU_FALLBACK_API_TOKEN: str = Field(
        default="",
        description="公网 mineru.net API Token（仅写 env/密钥管理，不能提交到仓库）",
    )
    MINERU_FALLBACK_MODEL: str = Field(
        default="vlm",
        description="公网兜底模型版本：vlm / pipeline / MinerU-HTML",
    )
    MINERU_FALLBACK_OCR: bool = Field(default=True, description="公网兜底是否开启 OCR")
    MINERU_FALLBACK_LANGUAGE: str = Field(default="ch", description="公网兜底文档语言（如 ch / en）")
    MINERU_FALLBACK_TIMEOUT: int = Field(default=1800, description="公网兜底解析总超时（秒）")
    MINERU_FALLBACK_MAX_CONCURRENCY: int = Field(default=1, description="公网兜底在途解析并发上限")

    # ---- S3 兼容对象存储（支持 MinIO / 华为云 OBS / 阿里云 OSS 等）----
    # 走 S3 协议：换云厂商只改 endpoint 与凭据；provider 标识服务商类型（用于适配差异）
    # endpoint 留空 = 未接入，调用时抛可读 503。MinIO 必须 path-style 寻址。
    S3_ENABLE: bool = Field(default=False, description="是否启用对象存储（文档原件/解析产物）")
    S3_PROVIDER: str = Field(default="minio", description="存储服务商类型：minio / huawei-obs / aliyun-oss / aws-s3")
    S3_ENDPOINT: str = Field(default="", description="S3 兼容服务地址；容器内填 http://service-brain-minio:9000，宿主进程填 http://<IP>:39900")
    S3_ACCESS_KEY: str = Field(default="", description="访问密钥（建议用最小权限子账号，不用 root）")
    S3_SECRET_KEY: str = Field(default="", description="访问密钥（敏感，仅写 env）")
    S3_BUCKET: str = Field(default="service-brain", description="默认桶名，启动时按 S3_AUTO_CREATE 幂等创建")
    S3_REGION: str = Field(default="us-east-1", description="区域；MinIO 不区分，但签名必须带（非 us-east-1 会附带 LocationConstraint）")
    S3_USE_SSL: bool = Field(default=False, description="endpoint 是否走 HTTPS（内网 MinIO 通常为 false）")
    S3_ADDRESSING_STYLE: str = Field(default="path", description="寻址风格：path（MinIO 必需）/ virtual（云厂商子域名风格）")
    S3_AUTO_CREATE: bool = Field(default=True, description="启动时自动建桶（已存在则跳过）")
    S3_TIMEOUT: float = Field(default=30.0, description="连接与读超时（秒）；大文件上传可适当调大")
    S3_PRESIGN_EXPIRE: int = Field(default=3600, description="预签名下载链接有效期（秒）")
    S3_KEY_PREFIX: str = Field(default="", description="对象键统一前缀（多环境共用一个桶时用于隔离）")
    STORAGE_UPLOAD_MAX_SIZE_MB: int = Field(
        default=100, description="系统管理-文件存储页单文件上传上限（MB），超限按 413 拒绝"
    )
    IO_THREAD_POOL_SIZE: int = Field(default=4, description="阻塞 IO 线程池并发（对象存储上传/下载等网络等待）")

    # 连接池配置
    ECHO_POOL: bool = Field(default=False, description="是否输出连接池日志")
    POOL_PRE_PING: bool = Field(default=True, description="连接前是否进行 ping 检测")
    FUTURE: bool = Field(default=True, description="是否使用 2.0 风格连接")
    POOL_RECYCLE: int = Field(default=3600, description="连接回收时间（秒）")
    POOL_SIZE: int = Field(default=5, description="连接池大小")
    MAX_OVERFLOW: int = Field(default=10, description="最大溢出连接数")
    POOL_TIMEOUT: int = Field(default=30, description="连接超时时间（秒）")
    POOL_USE_LIFO: bool = Field(default=False, description="是否使用 LIFO 连接策略")

    # 会话配置
    AUTOCOMMIT: bool = Field(default=False, description="是否自动提交")
    AUTOFLUSH: bool = Field(default=False, description="是否自动刷新（每次查询前把挂起变更刷入事务）")
    EXPIRE_ON_COMMIT: bool = Field(default=False, description="提交后是否过期实例")

    # ==================== 日志配置 ====================
    LOGGER_LEVEL: str = Field(default="INFO", description="日志级别")

    # ==================== 接口审计日志配置（表 sbp_ai_system_api_log） ====================
    API_LOG_ENABLE: bool = Field(default=True, description="是否开启接口审计日志")
    API_LOG_RECORD_METHOD: list[str] = Field(
        default=["POST", "PUT", "PATCH", "DELETE"],
        description="需要记录的请求方法（GET/HEAD/OPTIONS 默认不记录，避免查询与预检淹没写操作）",
    )
    API_LOG_SKIP_PATHS: list[str] = Field(
        default=["/docs", "/redoc", "/openapi.json", "/ui", "/static"],
        description="不参与审计的路径前缀：接口文档、前端产物与静态资源",
    )
    API_LOG_FORCE_PATHS: list[str] = Field(
        default=["/v1", "/v3"],
        description="命中即忽略方法白名单的路径前缀：契约 /v1 与 /v3 的请求均必须全量留痕",
    )
    API_LOG_USER_HEADER: str = Field(
        default="",
        description="回填操作人的请求头名；留空表示只认 request.state 回填，避免客户端伪造操作人",
    )
    API_LOG_AUTO_CREATE: bool = Field(default=True, description="启动时自动创建审计表（已存在则跳过）")
    API_LOG_RETENTION_DAYS: int = Field(default=90, description="审计日志保留天数，<=0 表示启动时不做过期清理")
    TRUSTED_PROXY_HOPS: int = Field(default=0, description="前置可信反向代理跳数，0 表示忽略代理头、仅取 TCP 对端地址")

    # ==================== /v1 接口安全请求头（契约接入层） ====================
    # 验签参数只有这一组：调用方标识、HMAC 共享密钥、时间戳窗口、nonce 保留时长、authorization 跨度。
    # 算法在 app/core/security_signature.py，错误码口径在 app/modules_api/base/errors.py。
    # 密钥只写在 env：留空＝未配置，验签失败关闭（契约 503 AUTHORIZATION_UNAVAILABLE）——
    # 宁可服务不可用，也不能因为缺密钥就把签名校验放过。
    CONTRACT_V1_CLIENT_ID: str = Field(default="gsi-service", description="认可的调用方标识（X-AI-Client-Id）")
    CONTRACT_V1_SHARED_SECRET: str = Field(default="", description="HMAC 共享密钥；留空＝未配置，验签失败关闭")
    CONTRACT_CLOCK_SKEW_MS: int = Field(default=300_000, description="时间戳容许窗口（毫秒），契约口径前后 5 分钟")
    CONTRACT_NONCE_TTL_SECONDS: int = Field(
        default=600, description="nonce 台账保留时长（秒）；须 ≥ 2×时钟窗口，否则窗口内重放可能漏判"
    )
    CONTRACT_AUTHORIZATION_MAX_TTL_MS: int = Field(
        default=120_000, description="authorization 签发-过期最大跨度（毫秒）"
    )

    # ==================== 正式接入层（/v1，T1.1–T1.5，app/modules_api/base） ====================
    CONTRACT_V1_ENABLE: bool = Field(
        default=True, description="是否挂载正式 /v1 与 /v3 契约路由；关闭后 /v1、/v3 完全不挂载（404）"
    )
    CONTRACT_TEST_ENABLE: bool = Field(
        default=False, description="是否挂载测试辅助路由（/v1/test/*）；生产环境必须关闭"
    )
    CONTRACT_IDEMPOTENCY_TTL_DAYS: int = Field(default=90, description="幂等台账保留天数（墓碑不清理）；契约同步查询窗口 30 分钟")
    CONTRACT_TENANT_ID: str = Field(default="gsi-default", description="契约固定租户（v2.1 口径）")

    # ==================== 语音质检出站（ADR-0013：app/core/clients/gsi_contract.py） ====================
    GSI_CONTRACT_BASE_URL: str = Field(default="", description="GSI 契约服务地址；留空＝未配置，出站调用直接失败")
    GSI_CONTRACT_CLIENT_ID: str = Field(default="ai-service", description="我方出站调用标识（X-AI-Client-Id）")
    GSI_CONTRACT_SHARED_SECRET: str = Field(
        default="", description="出站签名共享密钥；留空＝未配置，出站调用直接失败（不静默降级）"
    )
    GSI_CONTRACT_SIGN_PATH_REWRITE_FROM: str = Field(
        default="",
        description=(
            "签名路径前缀替换源：实际请求路径以此开头时，签名第 6 行改用 TO 前缀"
            "（网关重写口径，如 /gsi-test-api → /gsi-api）；与 TO 同时留空表示按实际路径签名"
        ),
    )
    GSI_CONTRACT_SIGN_PATH_REWRITE_TO: str = Field(
        default="", description="签名路径前缀替换目标；须与 FROM 成对配置"
    )
    GSI_CONTRACT_TIMEOUT: float = Field(
        default=10.0,
        description=(
            "GSI 出站请求超时（秒）：语音质检回调/规则目录与 CTI 目录拉取共用默认值；"
            "预测 03/04 出站传调用级 DEC_HTTP_TIMEOUT_SECONDS 覆盖"
        ),
    )
    QC_RULE_CATALOG_TTL: float = Field(
        default=5.0, description="qc04 规则目录进程内共享快照有效期（秒）；<=0 表示每次拉取"
    )
    QC_RULE_JUDGE_TIMEOUT: float = Field(default=60.0, description="语音质检规则判定场景的整体预算（秒）")
    QC_REPORT_SUMMARY_TIMEOUT: float = Field(
        default=60.0, description="语音质检报告摘要场景的整体预算（秒）"
    )

    # ==================== 座席辅助 CTI 匹配（ADR-0016：目录副本进程内快照） ====================
    CTI_CATALOG_REFRESH_SECONDS: float = Field(
        default=300, description="CTI 目录刷新节拍（秒）；<=0 表示每次请求触发刷新（测试用）"
    )
    CTI_CATALOG_MAX_STALE_SECONDS: float = Field(
        default=1800, description="旧目录副本自上次成功获取起最长可用时长（秒），超期按不可用处理"
    )
    CTI_CATALOG_FETCH_ATTEMPTS: int = Field(
        default=3, description="CTI 目录单轮刷新总尝试次数（首次 + 最多后台重试 2 次）"
    )
    CTI_CATALOG_RETRY_BACKOFF_SECONDS: float = Field(
        default=1.0, description="CTI 目录刷新重试退避基数（秒）"
    )
    CTI_MATCH_SCORE_THRESHOLD: int = Field(default=60, description="CTI 匹配分数阈值（含等于）")
    CTI_MATCH_MAX_RESULTS: int = Field(default=3, description="CTI 匹配最多返回条数")
    CTI_MATCH_IDEMPOTENCY_WINDOW_SECONDS: int = Field(
        default=300, description="同 request_id 同正文回放窗口（自首次成功响应起，秒）"
    )
    CTI_IDEMPOTENCY_RETENTION_DAYS: int = Field(
        default=90, description="CTI 幂等台账保留天数（2026-12-21 定稿 90 天）"
    )
    CTI_MATCH_TIMEOUT_SECONDS: float = Field(
        default=2.5, description="CTI 在线匹配整体预算（秒），超时映射为目录不可用"
    )

    # ==================== AI 预测（DEC）（ADR-0017：/v3/dec 与 03/04 出站） ====================
    # 挂载开关共用 CONTRACT_V1_ENABLE，不新增 DEC_ENABLE（Q4）；入站验签复用 CONTRACT_V1_* 与
    # GSI_CONTRACT_*，新增的只是 03/04 出站预算、缓存上限与话术场景超时。
    DEC_HTTP_TIMEOUT_SECONDS: float = Field(
        default=5.0, description="预测 03/04 单次出站超时（秒）；调用级 timeout 覆盖 GSI_CONTRACT_TIMEOUT"
    )
    DEC_HTTP_MAX_RETRIES: int = Field(
        default=2, description="预测 03/04 总预算内再试次数（仅网络/超时/5xx/429 等暂时性失败）"
    )
    DEC_HTTP_RETRY_BACKOFF_SECONDS: float = Field(
        default=0.2, description="预测 03/04 重试退避基数（秒），按指数退避递增"
    )
    DEC_TOTAL_BUDGET_SECONDS: float = Field(
        default=10.0, description="预测单次请求出站与话术生成总预算（秒）"
    )
    DEC_CONFIG_CACHE_MAX_ENTRIES: int = Field(
        default=32, description="预测 03 配置快照进程内缓存上限（LRU 淘汰）"
    )
    DEC_ANSWER_TIMEOUT: float = Field(
        default=30.0, description="预测话术生成场景 dec-answer 的超时预算（秒）"
    )

    @model_validator(mode="after")
    def _require_gsi_sign_path_rewrite_pair(self) -> "Settings":
        """签名路径重写的前后缀必须成对配置，单个留空会让重写静默失效并导致 401。"""
        source = self.GSI_CONTRACT_SIGN_PATH_REWRITE_FROM.strip()
        target = self.GSI_CONTRACT_SIGN_PATH_REWRITE_TO.strip()
        if bool(source) != bool(target):
            raise ValueError(
                "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM 与 GSI_CONTRACT_SIGN_PATH_REWRITE_TO 必须同时配置或同时留空"
            )
        return self

    @model_validator(mode="after")
    def _require_private_mineru_config(self) -> "Settings":
        """MinerU 启用时必须指向私有化解析服务，拒绝空地址与 mineru.net 公网 SaaS。"""
        if not self.MINERU_ENABLE:
            return self
        raw = (self.MINERU_BASE_URL or "").strip().rstrip("/")
        if not raw:
            raise ValueError("MINERU_BASE_URL 未配置：启用 MinerU 时必须指向私有化解析服务（如 http://<解析机>:8000）")
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not host:
            raise ValueError("MINERU_BASE_URL 必须是 http(s) 地址（如 http://<解析机>:8000）")
        if host == "mineru.net" or host.endswith(".mineru.net"):
            raise ValueError("MINERU_BASE_URL 禁止指向 MinerU 公网 SaaS（mineru.net），仅允许私有化部署地址")
        if self.MINERU_TIER not in {"flash", "basic", "standard", "advanced"}:
            raise ValueError("MINERU_TIER 必须是 flash / basic / standard / advanced 之一")
        if self.MINERU_OCR_MODE not in {"auto", "txt", "ocr"}:
            raise ValueError("MINERU_OCR_MODE 必须是 auto / txt / ocr 之一")
        if self.MINERU_TIMEOUT <= 0:
            raise ValueError("MINERU_TIMEOUT 必须为正整数（秒）")
        if self.MINERU_MAX_CONCURRENCY <= 0:
            raise ValueError("MINERU_MAX_CONCURRENCY 必须为正整数")
        return self

    @model_validator(mode="after")
    def _require_mineru_fallback_config(self) -> "Settings":
        """公网兜底默认关闭；显式开启时必须启用主解析、配置 token 且地址只能是 mineru.net。"""
        if not self.MINERU_FALLBACK_ENABLE:
            return self
        if not self.MINERU_ENABLE:
            raise ValueError("MINERU_FALLBACK_ENABLE=true 时也必须设置 MINERU_ENABLE=true")
        if not (self.MINERU_FALLBACK_API_TOKEN or "").strip():
            raise ValueError(
                "MINERU_FALLBACK_API_TOKEN 未配置：开启公网 mineru.net 兜底前请先注入可用 token"
            )
        raw = (self.MINERU_FALLBACK_BASE_URL or "").strip().rstrip("/")
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (host == "mineru.net" or host.endswith(".mineru.net")):
            raise ValueError("MINERU_FALLBACK_BASE_URL 必须是 https://mineru.net 域名（防止 token 外泄）")
        if self.MINERU_FALLBACK_MODEL not in {"vlm", "pipeline", "MinerU-HTML"}:
            raise ValueError("MINERU_FALLBACK_MODEL 必须是 vlm / pipeline / MinerU-HTML 之一")
        if self.MINERU_FALLBACK_TIMEOUT <= 0:
            raise ValueError("MINERU_FALLBACK_TIMEOUT 必须为正整数（秒）")
        if self.MINERU_FALLBACK_MAX_CONCURRENCY <= 0:
            raise ValueError("MINERU_FALLBACK_MAX_CONCURRENCY 必须为正整数")
        return self

    @model_validator(mode="after")
    def _require_database_password(self) -> "Settings":
        """必填校验：非 sqlite 时口令不能为空。

        口令曾经写死在源码里当默认值，等于把生产凭据随代码仓库分发；现在默认空串，
        配错/漏配必须在启动期就失败——否则报错会延后到第一次建连，且容易被当成网络问题。
        """
        if self.DATABASE_TYPE != DatabaseTypeEnum.SQLITE.value and not self.DATABASE_PASSWORD:
            raise ValueError(
                "DATABASE_PASSWORD 未配置：请在 env/.env.{0} 中设置 DATABASE_PASSWORD（源码不再内置默认口令）".format(
                    self.ENVIRONMENT
                )
            )
        return self

    @computed_field
    @property
    def database_url(self) -> str:
        """根据数据库类型自动拼接连接 URL

        口令按 URL 规则编码，避免密码含 @ / : / # 等字符时连接串被截断；
        charset 仅 MySQL 需要——asyncpg 遇到未知 query 参数会在建连阶段直接报错。
        """
        driver = DatabaseTypeEnum.async_driver_for(self.DATABASE_TYPE)
        if self.DATABASE_TYPE == DatabaseTypeEnum.SQLITE.value:
            return f"{driver}:///{self.DATABASE_NAME}"
        credential = f"{quote_plus(self.DATABASE_USER)}:{quote_plus(self.DATABASE_PASSWORD)}"
        url = (
            f"{driver}://{credential}"
            f"@{self.DATABASE_HOST}:{self.DATABASE_PORT}/{self.DATABASE_NAME}"
        )
        if self.DATABASE_TYPE == DatabaseTypeEnum.MYSQL.value:
            return f"{url}?charset=utf8mb4"
        return url

    @computed_field
    @property
    def async_db_url(self) -> str:
        """异步数据库连接 URI（别名，兼容 database.py）"""
        return self.database_url


# 全局配置单例（导入即用）
settings = Settings()
