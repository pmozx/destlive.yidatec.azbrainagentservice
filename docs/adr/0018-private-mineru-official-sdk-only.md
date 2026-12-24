# MinerU 私有化解析以官方 SDK 为主，公网 mineru.net 仅作显式兜底

MinerU 默认只走私有化部署与官方 `mineru==4.4.6` `MinerUApiParser`（`/v1/tasks`），后端也不再保留旧的 `mineru-open-sdk`（与官方包共用顶层 `mineru`，无法共存）或「token 为空即 flash」的静默降级。2026-12-24 修订：SIT 私有解析在共享主机上出现 `PDF render worker exited: -9`（子进程被 SIGKILL，属资源不足）后，按明确授权允许在**默认关闭、显式开启**的前提下调用公网 `mineru.net` v4 做一次兜底；主路径仍强制私有化地址，公网只承接资源/临时故障，不承接配置错误与确定失败。

**Status**: accepted（2026-12-24 修订）

## Considered Options

- **官方 `mineru==4.4.6` Python 包 + `MinerUApiParser`（主路径采用）**：与解析服务镜像同一精确版本；由 SDK 负责能力发现、哈希预检、上传、轮询、重试、下载与 ZIP → `ParseResult`；后端只在 `MineruClient` 内做薄门面（结果物化与字段收敛）。否决主路径自写 httpx `/v1/tasks` 客户端：协议细节（重试/取消/缓存预检/结果校验）需要长期跟官方迁移，且与「跟随官方升级」目标冲突。
- **另起 `file-parse-server` 包装服务**：多一个独立进程、SQLite 恢复记录与无鉴权入口，增加部署与排障面；仅在需要既有同步 multipart 接口时才有价值，本项目不采用。
- **主路径删除 SaaS 字段与降级逻辑（采用）**：移除 `mineru-open-sdk`、`MINERU_API_TOKEN / FLASH_BASE_URL / MODEL / OCR / LANGUAGE`；`MINERU_ENABLE=true` 时 `MINERU_BASE_URL` 必填且启动期拒绝空地址与 `mineru.net` 域名；档位由环境级 `MINERU_TIER` 固定，不再从 token 推导。
- **公网 `mineru.net` 兜底（2026-12-24 修订为显式 opt-in）**：不引入旧 `mineru-open-sdk`，由 `backend/app/core/clients/mineru_online.py` 用现有 `httpx` 直连 `https://mineru.net/api/v4`；默认 `MINERU_FALLBACK_ENABLE=false`，开启时必须注入 `MINERU_FALLBACK_API_TOKEN` 且基址只允许 `https://mineru.net` 域名。仅在私有路径超时、不可达或解析失败（如 OOM 子进程被杀）时兜底一次；鉴权、档位、输入文件与结果转换错误不兜底。

## Consequences

- **依赖面**：后端基础包引入官方 `mineru` 全套依赖（ONNX/llama.cpp/Gradio/docvortex 等），镜像变大；换来协议与官方同步。升级时必须让后端包版本与解析服务镜像版本保持一致（当前 4.4.6），并回归 `MineruClient` 适配测试。公网兜底不新增依赖（不装旧 SDK），避免顶层 `mineru` 包冲突。
- **超时与取消**：官方同步 `parse()` 超时不会取消远端任务；统一超时用 `parse_async(cancel_on_cancel=True)` + `asyncio.wait_for` 驱动，超时经协作取消触发 `POST /v1/tasks/{id}/cancel` 并映射 504。
- **错误映射**：SDK 结构化异常是私有 `_V1APIError` / `_APITransportError`，客户端只按 `code` / `stage` / `timed_out` 等属性映射为 502（解析/档位失败）、503（鉴权/不可达）、504（超时）；`quality_tier_unavailable` 明确失败、不自动降档。
- **公网兜底触发边界**：`fault` 归因决定是否兜底——超时、传输不可达、解析失败（含 SDK parse code 与未知调用异常）允许；`invalid_api_key`、`quality_tier_unavailable`、文件不存在、结果包空/缺失/转换失败不兜底。兜底只尝试一次；主路径与兜底都失败时合并成 502/503/504 可读异常，不暴露 token。
- **公网兜底安全与合规**：token 只放在发往 `mineru.net` API 的 `Authorization: Bearer` 头，预签名上传与结果包下载不带 Authorization；启动期校验基址必须是 `https://mineru.net` 域，防止 token 外泄；日志与 `meta` 记录 `provider`（`private` / `mineru.net`）。默认关闭，生产环境开启前必须完成数据外发合规审批。
- **公网结果映射**：适配器申请上传地址后上传原件、轮询批次、下载 `full_zip_url` 内存解包；读取 `full.md` / `*.md`、`*_content_list.json`、`layout.json`（作为 `middle_json` 归档）与图片，并按 `page_idx` + `extract_progress.total_pages` 还原 1 起连续分页（空页保留；无内容列表时退回单页 Markdown）。公网服务自身限制（≤200 MB、≤200 页、每日额度）与错误码（A0202/A0211 鉴权、-60005/-60006 大小页数、-60018/-60019 额度等）均映射为可读服务错误。
- **公网兜底并发**：使用独立进程级信号量 `MINERU_FALLBACK_MAX_CONCURRENCY`（默认 1），与私有 `MINERU_MAX_CONCURRENCY` 互不挤占；仅在私有路径错误满足兜底条件且开启后才进入公网槽位。
- **元数据**：`ParseResult` 不暴露 `task_id`，私有路径 `meta.task_id` 置空；`meta.mode` 取 `extensions.mineru.tier` 的实际档位（Office/HTML 等原生文档实际为 flash），`meta.model` 取 `mineru-<metadata.producer.version>`，耗时取 `duration_callback`；公网兜底 `meta.provider=mineru.net`、`mode=<vlm|pipeline|MinerU-HTML>`、`model=mineru.net-<model>`、`task_id=batch_id`。
- **产物口径**：4.x `default` 结果包（CPU/GPU、各档位）均含 `markdown.md`、`middle_json.json`、`structured_content.json`、`images/`；`content_list` 由官方 `mineru.render` 从 `middle_json` 渲染，不再有「flash 无版面块」分支；`parse-artifacts` 新增 `middle_json.json` 归档，保留既有 `full.md / content_list.json / images/` 键。
- **规范化分页**：`ParseResult.save()` 物化到内存后只做一次 typed 解析（`ParseResult.from_json`），`pages` 逐页用 `render_markdown(..., RenderMode.DEFAULT)` 渲染（1 起页号、保留空页），正文 `markdown` 仍取 `markdown.md`（干净 Markdown）；不在 `full.md` 中混入页结构。
- **并发闸门**：新增环境级 `MINERU_MAX_CONCURRENCY`（默认 1，进程内信号量）限制在途解析，避免默认 4 线程同时打满单卡/CPU 服务；未复用未使用的 `PARSE_THREAD_POOL_SIZE`；公网兜底另有独立并发闸门。
- **客户端边界**：`MineruConfig` 在构造时一次性读取环境配置（`extract()` 不再读全局 `MINERU_ENABLE`），代码默认档位为 `basic`；字节中转临时文件下沉客户端并保留原文件名；私有结果物化、规范化分页、错误映射与进程级并发闸门收口在 `app/core/clients/mineru.py`，公网协议适配与结果解包收口在 `app/core/clients/mineru_online.py`，`app/core/rag/mineru.py` 只做映射与注册。
- **验证边界**：已在本机 CPU standard 服务用真实两页 PDF 验证私有路径结构；GPU/vLLM 服务输出协议相同但本机无 GPU 未实测，GPU 机器到位后需补一次对比验收。公网路径以 `httpx.MockTransport` 回归协议、结果映射、错误与 token 隔离，真实 token 需在目标环境注入后再做一次端到端验收。

## 落地文档同步

`00-document/01-服务大脑AI项目需求与架构文档/09-MinerU私有化部署与VLM推理配置方案.md` §九、`GLOSSARY.md` 解析流水线「私有化 MinerU 解析」「公网 MinerU 兜底」已加指针；MinerU 镜像 Dockerfile 与 compose 已迁入 `devops/common-server/`，独立构建机 → 阿里云镜像仓库 → 部署机 pull + alias 流程见 `devops/README.md` §6.5.1 与 09 §3.4。
