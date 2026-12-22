# MinerU 私有化解析只走官方 SDK 的 V1 Tasks，移除公网 SaaS 与 flash 降级

AZ 部署硬约束是 MinerU 只能私有化、禁止访问 mineru.net 公网 SaaS；同时后端原实现基于 `mineru-open-sdk`（mineru.net `api/v4` 契约），与自部署 MinerU 4.x 的 `/v1/tasks` 不兼容，且以「token 为空即 flash」判定模式，会静默降级丢 `content_list` 与图片。本 ADR 钉住客户端路线与配置口径，避免后续升级时又出现第二套协议实现或公网兜底。

**Status**: accepted

## Considered Options

- **官方 `mineru==4.4.6` Python 包 + `MinerUApiParser`（采用）**：与解析服务镜像同一精确版本；由 SDK 负责能力发现、哈希预检、上传、轮询、重试、下载与 ZIP → `ParseResult`；后端只在 `MineruClient` 内做薄门面（结果物化与字段收敛）。代码量与升级路径跟官方一致。否决自写 httpx `/v1/tasks` 客户端：协议细节（重试/取消/缓存预检/结果校验）需要长期跟官方迁移，且与「跟随官方升级」目标冲突。
- **另起 `file-parse-server` 包装服务**：多一个独立进程、SQLite 恢复记录与无鉴权入口，增加部署与排障面；仅在需要既有同步 multipart 接口时才有价值，本项目不采用。
- **删除 SaaS 字段与降级逻辑（采用）**：移除 `mineru-open-sdk`、`MINERU_API_TOKEN / FLASH_BASE_URL / MODEL / OCR / LANGUAGE`；`MINERU_ENABLE=true` 时 `MINERU_BASE_URL` 必填且启动期拒绝空地址与 `mineru.net` 域名；档位由环境级 `MINERU_TIER` 固定，不再从 token 推导。
- **保留公网 SaaS 兜底**：直接违反 AZ 禁止公网访问的硬约束，且会让生产文档外发；不保留任何回退分支。

## Consequences

- **依赖面**：后端基础包引入官方 `mineru` 全套依赖（ONNX/llama.cpp/Gradio/docvortex 等），镜像变大；换来协议与官方同步。升级时必须让后端包版本与解析服务镜像版本保持一致（当前 4.4.6），并回归 `MineruClient` 适配测试。
- **超时与取消**：官方同步 `parse()` 超时不会取消远端任务；统一超时用 `parse_async(cancel_on_cancel=True)` + `asyncio.wait_for` 驱动，超时经协作取消触发 `POST /v1/tasks/{id}/cancel` 并映射 504。
- **错误映射**：SDK 结构化异常是私有 `_V1APIError` / `_APITransportError`，客户端只按 `code` / `stage` / `timed_out` 等属性映射为 502（解析/档位失败）、503（鉴权/不可达）、504（超时）；`quality_tier_unavailable` 明确失败、不自动降档。
- **元数据**：`ParseResult` 不暴露 `task_id`，`meta.task_id` 置空；`meta.mode` 取 `extensions.mineru.tier` 的实际档位（Office/HTML 等原生文档实际为 flash），`meta.model` 取 `mineru-<metadata.producer.version>`，耗时取 `duration_callback`。
- **产物口径**：4.x `default` 结果包（CPU/GPU、各档位）均含 `markdown.md`、`middle_json.json`、`structured_content.json`、`images/`；`content_list` 由官方 `mineru.render` 从 `middle_json` 渲染，不再有「flash 无版面块」分支；`parse-artifacts` 新增 `middle_json.json` 归档，保留既有 `full.md / content_list.json / images/` 键。
- **规范化分页**：`ParseResult.save()` 物化到内存后只做一次 typed 解析（`ParseResult.from_json`），`pages` 逐页用 `render_markdown(..., RenderMode.DEFAULT)` 渲染（1 起页号、保留空页），正文 `markdown` 仍取 `markdown.md`（干净 Markdown）；不在 `full.md` 中混入页结构。
- **并发闸门**：新增环境级 `MINERU_MAX_CONCURRENCY`（默认 1，进程内信号量）限制在途解析，避免默认 4 线程同时打满单卡/CPU 服务；未复用未使用的 `PARSE_THREAD_POOL_SIZE`。
- **客户端边界**：`MineruConfig` 在构造时一次性读取环境配置（`extract()` 不再读全局 `MINERU_ENABLE`），代码默认档位为 `basic`；字节中转临时文件下沉客户端并保留原文件名；结果物化、规范化分页、错误映射与进程级并发闸门都收口在 `app/core/clients/mineru.py`，`app/core/rag/mineru.py` 只做映射与注册。
- **验证边界**：已在本机 CPU standard 服务用真实两页 PDF 验证结构；GPU/vLLM 服务输出协议相同但本机无 GPU 未实测，GPU 机器到位后需补一次对比验收。

## 落地文档同步

`00-document/01-服务大脑AI项目需求与架构文档/09-MinerU私有化部署与VLM推理配置方案.md` §九、`00-document/92-服务大脑-环境资源与凭据清单/02-MinerU应用与部署说明.md` §七、`GLOSSARY.md` 解析流水线「私有化 MinerU 解析」「解析档位」已加指针；MinerU 镜像 Dockerfile 与 compose 已迁入 `devops/common-server/`，独立构建机 → 阿里云镜像仓库 → 部署机 pull + alias 流程见 `devops/README.md` §6.5.1 与 09 §3.4。
