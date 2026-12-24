# 09 · MinerU 私有化部署与 VLM 推理配置方案

> 文档编号 `01-09` · 版本 v1.2 · 2026-12-22 · 编制人 孟星旭
> 定位：MinerU 文档解析服务的私有化部署形态选型，以及「解析与 VLM 推理分离」时的配置口径与本项目接入改造清单。
> 状态：**客户端迁移与规范化分页重构已实施（2026-12-22）**；五环境当前统一使用 `basic` 档，`standard` 档待 GPU 资源到位后切换；MinerU 镜像 Dockerfile 与 compose 已迁至 `devops/common-server/`，独立构建机 → 阿里云镜像仓库 → 部署机拉取并打 alias 的流程见 §3.4 / §六（§七资源事项仍待确认）。
> 依据：MinerU 官方文档站（版本 `mineru-4.4.6`，2026-12-14 更新）、GitHub `opendatalab/MinerU` 仓库 `master` 分支的 `docker/compose.yaml` 与 `docker/china/Dockerfile`、本项目 `backend/` 现有实现。

---

## 一、背景与目标

### 1.1 现状

> 以下为改造前基线；2026-12-22 已按 §九 完成客户端迁移。

- 五个环境（dev / test / sit / uat / prod）的 MinerU 配置目前**完全一致**：`MINERU_BASE_URL` 与 `MINERU_FLASH_BASE_URL` 留空，走 `mineru-open-sdk` 的默认地址，即直连 **`https://mineru.net/api/v4` 公网 SaaS**（flash 默认 `https://mineru.net/api/v1/agent`）。
- 代码里 `MineruClient.mode` 只看 `MINERU_API_TOKEN` 是否为空：非空 → `precise`，为空 → `flash`（`backend/app/core/clients/mineru.py`）。`flash` 模式不产 `content_list` 与图片，因此 `parse-artifacts` 下的 `content_list.json`、`images/` 也不会落盘，页码归属退化为 PDF 文本兜底。
- 因此现状的问题不是「某几个环境落后」，而是**五个环境都不满足私有化**：文档原件会发往外网 SaaS，且私有化部署的 VLM（standard 档）从未启用。

### 1.2 目标

1. 文档原件不出内网：MinerU 解析服务私有化部署；当前五环境先统一 `basic` 档（无需 GPU），GPU/资源到位后切换 `standard` 档启用 VLM，产出 `content_list`、图片与页码映射。
2. 支持「解析主机无 GPU、VLM 推理放在独立 GPU 主机」的形态（官方 `model.vlm.server_url` 能力），避免为了 MinerU 单独给解析机配卡。
3. 明确本项目客户端（`MineruClient`）与私有化服务之间的协议差异和改造量，供排期与验收使用。

### 1.3 非目标

- 不在本文档写具体主机 IP、口令、API Key 等取值（取值以部署机 `backend/env/.env.<env>` 与运维台账为准）。
- 不涉及 GSI 侧语音质检（ASR）链路的推理资源。

---

## 二、MinerU 4.x 关键口径

### 2.1 档位（tier）

| 档位 | 内容 | 是否需要本地 GPU |
| --- | --- | --- |
| `flash` | 原生 PDF 文本抽取 / Flash OCR | 否 |
| `basic` | 小模型（ONNX/Torch），无 VLM | 否（可用 CPU） |
| `standard` | 小模型 + **VLM**（MinerU2.5 系列） | 是（本地或远程 VLM 服务） |
| `advanced` | 与 `standard` 同一套模型与环境，只是算力预算更高 | 是 |

- CPU 自动推荐：≥12 逻辑核 → Standard，4–11 核 → Basic，<4 核 → Flash；有 GPU 时四档全开。
- `--tier` 是上限约束；不传或传 `auto` 按上述规则自动推荐。
- **当前运行口径**：五个环境 `MINERU_TIER` 统一为 `basic`（CPU 可运行）；本文档的后续目标档位是 **`standard`**，待 GPU 资源到位再切换。

### 2.2 引擎与包

- 基础包 `mineru>=4.0,<5`：ONNX + llama.cpp + WebUI + SDK/API；Python 3.11–3.14。
- `mineru[torch]`：追加 Torch / Torchvision / Transformers / Accelerate（`torch>=2.7,<3`、`transformers>=5.10.1,<6`）。
- `mineru[full]`（`all` 为别名）：Linux 加 `vllm>=0.29,<0.31`，Windows 加 `lmdeploy>=0.17,<0.19`。
- 平台差异：Linux x86_64/aarch64 基础镜像为 ONNX/WebGPU 或 CPU + llama.cpp，装 `full` 后为 Torch + vLLM（或 LMDeploy）；Windows 基础包为 ONNX/DirectML + llama.cpp，`full` 为 Torch + LMDeploy；Apple Silicon 为 Torch/MPS + llama.cpp/Metal。
- 本项目后端 `requires-python >=3.12`，在 MinerU 支持范围内。

### 2.3 硬件门槛（官方口径）

| 项 | 要求 |
| --- | --- |
| 显存 | **8 GB 是规划起点，不是所有任务的保证**；ONNX 自动 GPU 选择要求独显总显存 ≥6 GiB（同型号多卡取最小值） |
| 内存 | 高吞吐本地方案建议 ≥16 GB 系统内存；Apple Silicon ≥16 GB 统一内存 |
| NVIDIA 架构 | Docker 镜像自 4.4.0 起要求 **Turing 及以上（Compute Capability ≥ 7.5）**；官方 Dockerfile 注释写明支持范围 7.5 ≤ CC ≤ 12.1（Turing / Ampere / Ada Lovelace / Hopper / Blackwell） |
| 共享内存 | 容器需 `--shm-size 32g` 与 `--ipc=host`（官方 compose 统一配置） |
| 发行版 | MinerU 2.2 起移除 `pipeline_old_linux`，**CentOS 7 不再支持**（sit 现有主机无法承载） |
| 模型权重 | 需下载并校验（见 §2.4） |

> 社区经验值（非官方文档）：VLM 实际可用显存需在 8 GB 以上留出 KV 缓存余量，常见配置为 16–24 GB 显存。资源申请时建议按 16 GB 显存档起步。

### 2.4 模型与配置目录

- VLM 模型为 **MinerU2.5 系列**（3.3 起切换为 `MinerU2.5-Pro-2605-1.2B`，1.2B 参数）。
- 配置与模型目录：`$MINERU_HOME/config.yaml`（默认 `~/.mineru`，可用 `MINERU_CONFIG` 覆盖）；模型目录 `model.base_dir`（默认 `~/.mineru/models`）。
- 权重来源 `MINERU_MODEL_SOURCE`：`auto | huggingface | modelscope | local`（国内环境常用 `modelscope`）。
- 下载与校验（`mineru-kit` 自带命令）：

```bash
mineru-kit models download --tier standard --small-backend torch --vlm-engine vllm --source modelscope
mineru-kit models verify   --tier standard --small-backend torch --vlm-engine vllm
```

- 离线运行：`model.source=local` + `MINERU_MODEL_SOURCE=local`（官方镜像的 ENTRYPOINT 已默认导出 `MINERU_MODEL_SOURCE=local`）。注意 `verify` 只是文件校验，不等于推理验收，验收需实际解析一份文档（见 §六）。

---

## 三、部署形态选型

### 3.1 四种形态对照

| 形态 | 组成 | 硬件 | 适用 | 结论 |
| --- | --- | --- | --- | --- |
| **A. 解析机 CPU + 独立 VLM 服务（跨机）** | 解析机（无 GPU）跑应用 + `mineru-api`（或进程内 SDK）；GPU 机只跑 VLM 推理服务 `mineru-openai-server`（`mineru-kit vlm-server`，端口 30000） | 解析机：≥16 核 / ≥16 GB 内存（满足 standard 档 CPU 推荐）；GPU 机：NVIDIA Turing+ / 显存 ≥8 GB（建议 16 GB+） | 解析主机不方便配卡；想让 GPU 资源集中复用 | **推荐作为 dev / test / sit 的落地形态**（与「CPU 解析 + 推理模型处理 VLM」的口径一致） |
| **B. 单机 GPU 一体化** | 一台 GPU 机按官方 `docker/compose.yaml` 起 `openai-server` + `api`（+ 可选 `router` / `webui`），解析与 VLM 同机 | 同形态 A 的 GPU 机，另加 CPU/内存承载解析 | uat / prod 若允许独立 GPU 主机，最省心、与官方镜像一致 | uat / prod 的首选形态 |
| **C. 进程内 Python SDK（无独立服务）** | 应用进程内 `from mineru.parser import parse` 直接解析（`standard` 档要求本机已备好运行环境与模型） | 同 B（必须本机有 GPU 或已配置远程 VLM `server_url`） | dev / test 快速验证；不想多维护一个 HTTP 服务 | 可用于联调验证；不适合多副本部署（权重重复加载占显存） |
| **D. 维持公网 SaaS** | 现状 | 无 | 仅作回滚兜底与对照基线 | 不作为目标形态 |

### 3.2 形态 A 的部署要点（推荐）

1. **GPU 机**（VLM 推理服务，OpenAI 兼容协议，只服务 MinerU2.5 权重）：

```bash
# 官方 compose 中的 openai-server 服务等价命令（镜像可用 §3.4 推送的 GPU 镜像 alias mineru-gpu:4）
docker run --gpus all --ipc=host --shm-size 32g -p 30000:30000 \
  -e MINERU_MODEL_SOURCE=local \
  mineru-gpu:4 mineru-kit vlm-server --host 0.0.0.0 --port 30000
# 显存不足时降低 KV 缓存占用：追加 --gpu-memory-utilization 0.5，仍不足再降到 0.4 及以下
```

   健康检查：`curl -f http://<gpu-host>:30000/health`。

2. **解析机**（应用 + MinerU 解析）：

   - CPU 解析机直接使用已迁移的 `devops/common-server/docker-compose-mineru-cpu.yml`（`Dockerfile.mineru-cpu` 为基础包 ONNX + llama.cpp，无 NVIDIA 预留、不依赖 CUDA 驱动；不要用 GPU 的 `Dockerfile.mineru-gpu` 底包）。它可独立承担 `basic` 档解析；若后续要跑 `standard` 且 VLM 在独立 GPU 机，按下一行把 VLM 指向 GPU 机。
   - 解析机的 MinerU 配置中把 VLM 指向 GPU 机（配置文件 `~/.mineru/config.yaml` 或环境变量；容器部署时通过挂载配置或环境变量注入）：

```yaml
model:
  vlm:
    server_url: http://<gpu-host>:30000/v1   # 末尾 /v1 会被归一化；反代路径前缀会保留
    api_key: <如 VLM 服务启用了鉴权>          # 也可用环境变量 MINERU_MODEL_VLM_API_KEY
    model: <默认取服务侧模型名>              # 也可用环境变量 MINERU_MODEL_VLM_MODEL
    http_timeout: 600
    max_concurrency: 100
```

   - 解析机的服务入口用 `mineru-kit api-server --host 0.0.0.0 --port 8000`（已包含在 `docker-compose-mineru-cpu.yml` / `docker-compose-mineru-gpu.yml` 的 `api` 服务中），健康检查 `GET /v1/health`；多解析机场景可在前面加 `mineru-kit router`（8002 端口，`--local-gpus auto --worker-tier standard --worker-concurrency 1`，或以 `--local-gpus none --upstream-url http://mineru-api:8000` 聚合已有 api 服务）。`webui`（7860）仅调试用，生产可不起。

### 3.3 镜像文件位置与独立构建机

MinerU 解析服务的镜像与编排文件已统一迁入 `devops/common-server/`（原 92 资源清单中的副本已移除）：

| 文件 | 用途 | compose 需要的镜像名 |
| --- | --- | --- |
| `devops/common-server/Dockerfile.mineru-cpu` | CPU 镜像（基础包，ONNX + llama.cpp） | `mineru-cpu:4` |
| `devops/common-server/docker-compose-mineru-cpu.yml` | CPU 编排（`api` / `webui` profile，无 GPU 预留） | 同上 |
| `devops/common-server/Dockerfile.mineru-gpu` | GPU 镜像（NVIDIA，`mineru[torch]` + vLLM） | `mineru-gpu:4` |
| `devops/common-server/docker-compose-mineru-gpu.yml` | GPU 编排（`api` / `webui` profile，预留 GPU 0） | 同上 |

- 两个 Dockerfile 均已固定 `mineru==4.4.6`（与后端依赖及解析服务版本一致）；构建时下载模型权重，构建机无需 GPU，但需足够的磁盘、内存和出网能力（默认 apt/PyPI 走清华源、`mineru-kit models download` 走 ModelScope，可用 `--build-arg PYPI_INDEX_URL=... / APT_MIRROR=...` 覆盖）。
- **构建机与部署机分离**：独立构建机只负责 `docker build` / `docker push`；部署机不构建，只 `docker pull` + `docker tag` alias + `docker compose up -d`。
- **共享网络与连接地址**：CPU / GPU 编排都把 `mineru-api`、`mineru-webui` 接入外部共享网络 `service-brain-agent`（与 `brain-agent-server`、`common-server` 其他编排一致；网络缺失时先 `docker network create service-brain-agent`）。**同一 Docker 宿主**上的应用容器可把 `MINERU_BASE_URL` 填为 `http://mineru-api:8000`（按服务名解析）；**MinerU 部署在独立机器时不能跨机解析该服务名**，必须填 `http://<解析机内网IP>:8000` 或跨机 DNS/反代地址；宿主机直跑的后端也不能解析容器服务名。
- 构建机需与部署机同 CPU 架构（通常为 `linux/amd64`；跨架构构建时在 `docker build` 加 `--platform linux/amd64`）。GPU 镜像的构建机可无 GPU，但部署机需匹配的 NVIDIA Turing+ 显卡与驱动（以及 Docker GPU 支持）。
- 版本升级/回滚：改 Dockerfile 中的精确版本或基础镜像后重新构建并推送新 tag；部署机按 tag 重新拉取，不使用 `:latest` 作为发布 tag。
- 官方国内构建文件 `docker/china/Dockerfile`（`master` 分支）要点（本地 `Dockerfile.mineru-gpu` 即据此整理，并增加 apt/pip 国内源参数与精确版本固定）：

```dockerfile
FROM docker.m.daocloud.io/vllm/vllm-openai:v0.30.0
# 0.30.0（CUDA 12.9）镜像在 amd64 上 import torchvision 失败（vllm issue #59057），
# 可改用注释中的备选底座： vllm/vllm-openai:v0.29.0-cu129
RUN apt-get update && apt-get install -y libgl1
RUN python3 -m pip install -U 'mineru[torch]==4.4.6' -i https://mirrors.aliyun.com/pypi/simple --break-system-packages
ENV MINERU_MODEL_SMALL_BACKEND=torch MINERU_MODEL_VLM_ENGINE=vllm
RUN mineru-kit models download --tier standard --small-backend torch --vlm-engine vllm -s modelscope
ENTRYPOINT ["/bin/bash", "-c", "export MINERU_MODEL_SOURCE=local && exec \"$@\"", "--"]
```

- `docker/china/` 下另有 `corex / dcu / gcu / kxpu / maca / mlu / musa / npu / ppu` 等国产卡 Dockerfile，官方文档注明这些旧适配面向 MinerU < 4，本次不采用（除非 GPU 来源落定为国产卡，则需单独评估）。

### 3.4 阿里云镜像仓库：构建、推送、拉取与 alias 部署

流程：**独立构建机 build + push 到阿里云容器镜像仓库（ACR） → 部署机 pull → `docker tag` 打 alias 为 compose 需要的镜像名 → `docker compose up -d`**。

约定变量（`DOCKER_REPO_URL` / `DOCKER_REPO_NAMESPACE` 与 `devops/scripts/deploy-defaults.sh` 中的现有默认值保持一致；账号口令不写入仓库）：

```bash
export DOCKER_REPO_URL="crpi-7nbh1cvsjd338a37.cn-qingdao.personal.cr.aliyuncs.com"
export DOCKER_REPO_NAMESPACE="yidatec-mxx"
export MINERU_TAG="4.4.6"   # 固定与 MinerU 版本一致，不加时间戳
```

1. **构建机（CPU 镜像）**

```bash
cd service_brain_agent
docker login "$DOCKER_REPO_URL"
docker build -f devops/common-server/Dockerfile.mineru-cpu \
  -t "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-cpu:$MINERU_TAG" .
docker push "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-cpu:$MINERU_TAG"
```

2. **构建机（GPU 镜像）**

```bash
docker build -f devops/common-server/Dockerfile.mineru-gpu \
  -t "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-gpu:$MINERU_TAG" .
docker push "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-gpu:$MINERU_TAG"
```

> `docker login` 使用团队分配的阿里云镜像仓库凭证（`~/.docker/config.json` 或 CI 注入，不入库）。推送后可回读版本确认：`docker run --rm "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-cpu:$MINERU_TAG" python3 -c 'from mineru.version import __version__; print(__version__)'`。

3. **部署机（拉取并 alias）**

```bash
docker login "$DOCKER_REPO_URL"

# CPU 部署机
docker pull "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-cpu:$MINERU_TAG"
docker tag "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-cpu:$MINERU_TAG" mineru-cpu:4

# GPU 部署机
docker pull "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-gpu:$MINERU_TAG"
docker tag "$DOCKER_REPO_URL/$DOCKER_REPO_NAMESPACE/mineru-gpu:$MINERU_TAG" mineru-gpu:4
```

`docker tag` 只是在本机给同一个镜像再起别名，不复制也不重新下载；alias 名 `mineru-cpu:4` / `mineru-gpu:4` 必须与 compose 中 `image:` 字段一致。之后启动：

```bash
# CPU（解析 API :8000；webui 为可选调试 profile）
docker compose -f devops/common-server/docker-compose-mineru-cpu.yml --profile api up -d

# GPU（解析 API :8000，占用 GPU 0）
docker compose -f devops/common-server/docker-compose-mineru-gpu.yml --profile api up -d
```

日常无需变更 `MINERU_TAG`（固定为 `4.4.6`）；升级 MinerU 版本时同步改 Dockerfile 中的版本号与 `MINERU_TAG` 后重新「构建机 push → 部署机 pull + `docker tag` → `up -d`」。新的 `docker tag` 会覆盖本地同名 alias；如需回退旧版本，用对应的 `MINERU_TAG` 重新 pull + tag。

---

## 四、VLM 推理配置的关键边界

### 4.1 `model.vlm.*` 字段

| 字段 | 环境变量 | 默认 | 说明 |
| --- | --- | --- | --- |
| `model.vlm.engine` | `MINERU_MODEL_VLM_ENGINE` | `auto` | `llama-cpp / vllm / lmdeploy / mlx / auto` |
| `model.vlm.server_url` | — | 无 | 远程 VLM 服务地址，必须 http(s)，不允许内嵌凭据/查询串/fragment；末尾 `/v1` 自动归并，反代路径前缀保留 |
| `model.vlm.api_key` | `MINERU_MODEL_VLM_API_KEY` | 空 | 远程 VLM 服务鉴权 |
| `model.vlm.model` | `MINERU_MODEL_VLM_MODEL` | 服务默认 | 远程 VLM 模型名 |
| `model.vlm.http_timeout` | — | `600` | 单次 HTTP 超时（秒） |
| `model.vlm.max_concurrency` | — | `100` | 并发上限 |

### 4.2 三类「远程连接」不能混用

| 连接 | 配置 | 对端是什么 |
| --- | --- | --- |
| ① V1 文档解析服务 | `MINERU_API_URL` / `MINERU_API_KEY`（SDK `MinerUApiParser(api_url=..., api_key=...)`） | 自部署的 `mineru-kit api-server`（`/v1/tasks`、`/v1/file_parse`） |
| ② 远程 VLM 推理 | `model.vlm.server_url` 等（§4.1） | `mineru-kit vlm-server`（OpenAI 兼容推理，加载 **MinerU2.5 权重**） |
| ③ 文档后处理 LLM | `llm_aided.*`（默认关闭：`title_leveling`、`cross_page_table_cell_merge`） | 通用对话模型 |

- **② 不是通用对话网关**：AZ 侧 AI 网关的两把密钥是对话模型（`chat`）凭据，**不能**填到 `model.vlm.server_url` / `model.vlm.api_key`；② 的服务必须跑 MinerU2.5 权重（官方 `openai-server` 服务）。
- 4.1+ 的主 API 是 `/v1/tasks`，不再有旧版 `/file_parse`、`/tasks` 路由；同步 `POST /v1/file_parse` 由单独的包装服务 `file-parse-server` 提供。
- 4.2.0+ 对 URL 输入启用了 SSRF 防护（拒绝内网/回环/链路本地/元数据地址，不跟随重定向，忽略代理环境变量），因此本项目应始终以**本地上传**方式提交原件，不传 URL。
- 任务超时：`--task-timeout` 默认 3600 秒；`GET /v1/usage` 可查吞吐。
- 压测与批处理：官方 SDK 建议一批任务复用一个 `MinerUApiParser` 实例；失败/取消/网络错误在 SDK 内转为异常。

---

## 五、本项目侧接入改造清单

> 本节保留改造前的现状分析与候选落点作背景；最终落地实现与验证记录见 §九。

### 5.1 协议差异（必须先解决）

- 现装依赖 `mineru-open-sdk>=0.2.5,<0.3`（`backend/pyproject.toml`）的契约是 **mineru.net `api/v4`**（Bearer token → 提交 → 预签名上传 → 轮询 → 下载 `full_zip_url`）；自部署 4.x 是 **`/v1/tasks`**（`/v1/file_parse`），两者**不通用**。仅改 env 的 `MINERU_BASE_URL` 不能把现有客户端接到私有化服务。
- **包名冲突**：`mineru-open-sdk 0.2.5` 与官方 `mineru` 包顶层模块名都是 `mineru/`，不能共存于同一虚拟环境；`mineru_sdk_available()` 用 `find_spec("mineru")` 判断也会因此失真。需二选一或隔离（例如：`MineruClient` 内改为基于 httpx 直连自部署 `/v1/tasks` 协议，卸掉 `mineru-open-sdk`；或者整体切到官方 `mineru` 包，用 `MinerUApiParser` / `mineru.parser.parse`）。

### 5.2 代码落点

| 位置 | 现状 | 私有化后要做的事 |
| --- | --- | --- |
| `backend/app/core/clients/mineru.py` → `MineruClient.mode` | token 非空 → `precise`，否则 `flash` | 私有化 standard 档没有 token 概念；需按「配置了私有化 `base_url`（或新增开关）」判定模式，**绝不能在未配置 token 时静默退化为 flash**（否则丢 `content_list`/图片） |
| `MineruClient._new_client` / `extract` | 调 SDK `client.extract` / `client.flash_extract` | 改为 `/v1/tasks` 提交 + 轮询 + 下载结果，或改用官方 SDK；映射到既有 `MineruDocument(markdown, content_list, images, page_count, filename, task_id, mode, model, elapsed_ms)` |
| `MineruClient._to_document` | 要求 `state == "done"`、markdown 非空，否则 502 | 继续保留这两条校验；补充对任务失败/超时/取消的 502 映射与错误文案 |
| 旧参数 `model` / `ocr` / `language` | 原样传给 SDK `extract` | 与 4.x 新 API 的参数（档位、`ocr_mode`、页码范围等）做映射；`MINERU_LANGUAGE` 在新版中的作用待确认 |
| `backend/app/core/rag/mineru.py` | `meta` 记录 `mode` / `model`；`page_map=build_page_map(content_list)`；`ParsedImage` 来自 `images` | 私有化后 `mode`/`model` 的取值口径要定（建议 `mode` 仍产 `precise` 或固定 `private`，需检查消费方对 `flash`/`precise` 的分支判断）；图片与 `content_list` 的字段结构要对齐现有 `build_page_map` 与 `artifacts.py` |
| `backend/app/modules/kb/parse_job/artifacts.py` | `content_list` 非空才写 `content_list.json`，否则页码回退 PDF 文本 | private standard 档应稳定产出 `content_list`，验收时以此文件与 `images/` 是否落盘为准 |
| `backend/app/config/setting.py` | `MINERU_*` 共 7 项（`ENABLE / API_TOKEN / BASE_URL / FLASH_BASE_URL / MODEL / TIMEOUT / OCR / LANGUAGE`） | 新增或复用 env 项指向自部署解析服务（`api-server` 的 `http://<解析机>:8000`）与 VLM 服务（§4.2）；`MINERU_API_TOKEN` 在私有化形态下不再作为模式开关 |
| 五个 `backend/env/.env.<env>` | `MINERU_ENABLE=true`、`MINERU_MODEL=vlm`、`MINERU_TIMEOUT=300`、`MINERU_BASE_URL=` 空 | 私有化地址放 env（地址不是我方密钥，可随环节区分）；**`MINERU_TIMEOUT=300` 需重估**：代码默认 1800，官方服务侧单任务超时 3600、VLM `http_timeout` 默认 600，300 秒对 standard 档大文档偏紧 |
| 并发 | `PARSE_THREAD_POOL_SIZE=4` | 解析机与 GPU 机的并发要一起评估：解析机 4 线程同时提交 → VLM 服务排队/显存压力；可按 `max_concurrency` 与 GPU 显存实测调整 |

### 5.3 建议的切换顺序

1. 先起 GPU 机 VLM 服务与解析机 `api-server`，用官方自带工具（`mineru-kit` CLI 或 `webui`）验证 standard 档解析成功（§六）。
2. 再改 `MineruClient` 的协议与模式判断，保持 `MineruDocument` 出参不变，确保 `parse-artifacts` 行为回归。
3. 最后把各环境 env 指向内网地址，并准备回滚值（恢复为空即回公网 SaaS）。

---

## 六、部署与验收步骤

1. **镜像构建与推送（独立构建机）**：按 §3.4 在构建机执行 `docker build` + `docker push`，把 `mineru-cpu:<TAG>` / `mineru-gpu:<TAG>` 推到阿里云镜像仓库；构建机无需 GPU，但需与部署机同 CPU 架构。
2. **部署机拉取与 alias**：`docker pull` 后 `docker tag ... mineru-cpu:4`（或 `mineru-gpu:4`），再启动对应编排：
   - CPU 部署机：`docker compose -f devops/common-server/docker-compose-mineru-cpu.yml --profile api up -d`；
   - GPU 部署机：`docker compose -f devops/common-server/docker-compose-mineru-gpu.yml --profile api up -d`（单机 GPU 一体化；解析机无 GPU + 独立 VLM 时按 §3.2 配置 `model.vlm.server_url`）。
   健康检查：`curl -f http://<解析机>:8000/v1/health`；`GET /v1/usage` 可读。
3. **应用配置**：把各环境 `backend/env/.env.<env>` 的 `MINERU_BASE_URL` 指向解析服务：与应用容器同 Docker 宿主且共享 `service-brain-agent` 网络时填 `http://mineru-api:8000`；MinerU 在独立机器时填 `http://<解析机内网IP>:8000`（服务名不能跨机解析）。当前五环境 `MINERU_TIER=basic`，GPU 就绪后改 `standard`。需要鉴权时设置 `MINERU_API_KEY`（与启动参数 `--api-key` 一致）。
4. **解析验收**：提交一份含图片与表格的 PDF（走本地上传，不走 URL），确认：
   - 返回 Markdown 非空、含图片引用与表格；
   - 应用侧 `parse-artifacts/<job_id>/` 落盘 `full.md`、`middle_json.json`、`content_list.json` 与 `images/`；
   - 解析步骤快照记录 `page_count`，正文页标记 `<<<PAGE n>>>` 按解析器规范化页结构逐页生成（空页也保留标记），切片页码与页图联动正确，不再做正文文本反查；
   - 日志 `==== MinerU 解析完成（{}）：{} 页，{} 字，{} 图，模式 {}，耗时 {}ms ====` 中图数 > 0。
5. **吞吐与超时**：并发 4 份中等文档观察 GPU 显存与排队（显存吃紧先调低 `--gpu-memory-utilization`），确认 `MINERU_TIMEOUT` 足够。
6. **回滚**：应用侧回退部署版本或恢复 env 配置；MinerU 服务侧用历史 `MINERU_TAG` 重新 `docker pull` + `docker tag` alias 后 `docker compose up -d`。

---

## 七、待确认问题

| 编号 | 问题 | 阻塞什么 | 建议默认 |
| --- | --- | --- | --- |
| Q1 | GPU 主机来源与归属环境（自建 / 客户提供 / 复用其他业务卡） | 形态 A/B 能否落地、显存规格 | 按 16 GB 显存档、Turing 及以上申请一张卡，独立主机 |
| Q2 | 五环境各自部署几套 MinerU（每环境一套 vs 共用一套内网服务） | env 地址口径、资源量 | dev/test 共用一套；sit/uat/prod 各自独立 |
| Q3 | 解析机与 GPU 机是否同网段、是否需要反代/HTTPS | `model.vlm.server_url` 写法与防火墙 | 同 VPC 内网明文，反代加路径前缀时注意保留前缀 |
| Q4 | 私有化服务对外协议是否需要鉴权（`api_key`） | `MINERU_API_KEY` / `model.vlm.api_key` 是否配置 | 内网可先不鉴权，跨网段必须开 |
| Q5 | 客户端改造路线：改 `MineruClient` 直连 `/v1/tasks`（保留 httpx） vs 整体换官方 `mineru` 包 | 改动面与是否保留 flash 公网兜底 | **已定（2026-12-22）**：整体换官方 `mineru==4.4.6` 包 `MinerUApiParser`，`MineruClient` 只做薄门面；删除 `mineru-open-sdk` 与 SaaS 配置，不回退公网 |
| Q6 | `MINERU_TIMEOUT` 从 300 调到多少 | 大文档超时率 | **已定（2026-12-22）**：五环境默认 `1800` 秒，超时通过 `parse_async(cancel_on_cancel=True)` 联动取消远端任务 |
| Q7 | `mode` 字段取值（沿用 `precise` / 新增 `private`） | 下游展示与判断 | **已定（2026-12-22）**：`mode` 记服务端实际档位（`flash/basic/standard/advanced`），`model` 记 `mineru-<producer.version>`，`task_id` 置空 |

---

## 八、参考资料

- MinerU 文档站（版本 4.4.6）：`https://opendatalab.github.io/MinerU/zh/`，重点页面：使用说明 → 档位与硬件要求、快速开始 → Docker 部署、快速开始 → 扩展模块（远程 VLM / `model` 配置）、模型来源配置、SDK API。
- GitHub `opendatalab/MinerU`（默认分支 `master`）：
  - `docker/compose.yaml`（`openai-server` / `api` / `router` / `webui` 四套服务与启动命令）
  - `docker/china/Dockerfile`（国内镜像构建）
- 项目内关联：`01-06` 文档解析预处理技术方案；`01-07` 现状基线；`01-08` 大文件解析与页码归属风险说明。

---

## 九、实施记录（2026-12-22）

决策见 ADR-0018（私有化 MinerU 只走官方 SDK 的 V1 Tasks，移除公网 SaaS 与 flash 降级）。

### 9.1 代码与配置落点

| 位置 | 变更 |
| --- | --- |
| `backend/pyproject.toml` / `uv.lock` | 移除 `mineru-open-sdk`，安装官方 `mineru==4.4.6`（与解析服务镜像版本一致） |
| `backend/app/core/clients/mineru.py` | 改用官方 `MinerUApiParser`（`/v1/tasks`）：`parse_async(cancel_on_cancel=True)` + `asyncio.wait_for` 统一超时并取消远端任务；构造时读取一次 `MineruConfig` 配置快照（代码默认 `basic`、不再在 `extract()` 内读全局开关）；`ParseResult.save()` 物化后只做一次 typed 解析，官方 `mineru.render` 渲染 `content_list` 并逐页渲染规范化分页 `pages`（1 起页号 + 每页 Markdown，含空页）；SDK 错误码映射 502/503/504；字节输入临时文件与进程级并发闸门都收口在客户端 |
| `backend/app/core/rag/mineru.py` + `parsers.py` | 解析器只做映射与启动注册；`ParsedDocument` 以 `pages`（规范化分页）替代 `page_map`，新增 `middle_json`；`meta.mode` 取实际档位、`meta.model=mineru-<producer.version>`、`task_id` 置空、耗时取 SDK `duration_callback` |
| `backend/app/modules/kb/parse_job/page_marks.py` + `runner.py` | 页标记改为按 `ParsedDocument.pages` 直接生成 `<<<PAGE n>>>`（空页也保留标记），不再从正文文本反查；`parse_job` 续跑快照用 `page_count`，兼容读取旧快照的 `page_map` 仅推算总页数 |
| `backend/app/modules/kb/parse_job/artifacts.py` | `parse-artifacts/<job_id>/` 新增归档 `middle_json.json`，既有 `full.md / content_list.json / images/` 键保持不变；预签名投影新增 `middle_json_key / middle_json_url` |
| `backend/app/core/document/preprocess.py` | 删除「PDF 超出 MinerU flash 限制，建议配置 token」告警 |
| `backend/app/config/setting.py` + 五个 `env/.env.<env>` | 删除 `MINERU_API_TOKEN / FLASH_BASE_URL / MODEL / OCR / LANGUAGE`；新增私有化配置（下表），启用时 `MINERU_BASE_URL` 必填且拒绝 `mineru.net`；另设默认关闭的公网兜底配置（`MINERU_FALLBACK_*`），显式开启时要求 token 且基址仅允许 `https://mineru.net` |
| 镜像与编排 | 从 92 资源清单迁入 `devops/common-server/`：`Dockerfile.mineru-cpu`、`Dockerfile.mineru-gpu`（固定 `mineru==4.4.6`）、`docker-compose-mineru-cpu.yml`、`docker-compose-mineru-gpu.yml`；构建/推送/alias 流程见 §3.4 |

| 配置项 | 五环境当前值 | 说明 |
| --- | --- | --- |
| `MINERU_ENABLE` | `true` | 关闭时不做地址校验，PDF/Office/图片提示不支持 |
| `MINERU_BASE_URL` | 五环境当前均：`http://mineru-api:8000` | 私有解析服务根地址（共享网络 `service-brain-agent` 的服务名）；**独立机器或宿主机直跑部署时改用 `<解析机内网IP>:8000` 或跨机 DNS**。空或指向 `mineru.net` 启动失败 |
| `MINERU_API_KEY` | 空 | 对应 `api-server --api-key`；生产建议开启并保持一致 |
| `MINERU_TIER` | `basic` | 五环境当前统一 `basic`（CPU 可运行）；GPU 到位后切 `standard` 启用 VLM |
| `MINERU_OCR_MODE` | `auto` | `auto / txt / ocr` |
| `MINERU_TIMEOUT` | `1800` | 总超时秒数；超时联动取消远端任务 |
| `MINERU_MAX_CONCURRENCY` | `1` | 进程内在途解析上限；GPU 多卡/显存充裕时可调大 |
| `MINERU_FALLBACK_ENABLE` | `false` | 是否允许私有化失败后兜底 `mineru.net`（默认关闭；鉴权/档位/输入错误不兜底） |
| `MINERU_FALLBACK_BASE_URL` | `https://mineru.net/api/v4` | 公网兜底 API 根地址；只允许 `https://mineru.net` 域名，防止 token 外泄 |
| `MINERU_FALLBACK_API_TOKEN` | 空 | 公网 mineru.net Token；只写 env/密钥管理，不提交仓库；开启兜底时必填 |
| `MINERU_FALLBACK_MODEL` | `vlm` | `vlm / pipeline / MinerU-HTML` |
| `MINERU_FALLBACK_OCR` / `MINERU_FALLBACK_LANGUAGE` | `true` / `ch` | 公网请求的 OCR 开关与文档语言 |
| `MINERU_FALLBACK_TIMEOUT` / `MINERU_FALLBACK_MAX_CONCURRENCY` | `1800` / `1` | 公网兜底总超时与独立并发上限 |

> 公网兜底默认关闭，仅在私有路径出现超时/不可达/解析失败（如 SIT 共享机内存不足导致 `PDF render worker exited: -9`）时尝试一次；`meta.provider` 记录 `private` 或 `mineru.net`。生产环境开启前须完成数据外发合规审批，SIT 可在部署侧注入 token 并设置 `MINERU_FALLBACK_ENABLE=true`。

### 9.2 CPU 实机验证（MinerU 4.4.6，`mineru-cpu:4`，`standard` 档）

- 部署命令：`docker compose -f devops/common-server/docker-compose-mineru-cpu.yml --profile api up -d`（验证时使用同名镜像 `mineru-cpu:4`）；健康检查返回 `version=4.4.6`、`task_output_formats=["default","docx","html","latex"]`。
- 两页 PDF（含标题、段落与嵌入图片）经官方 SDK 解析：
  - 结果包经 `ParseResult.save()` 产出 `markdown.md`、`middle_json.json`、`structured_content.json`（无 `content_list.json` 文件）；
  - `middle_json`：`schema="docvortex.middle"`、`schema_version="2.0"`、`extensions.mineru.tier="standard"`、`metadata.producer.version="4.4.6"`，页面 `page_idx` 从 0 起，块 `bbox` 为 0–1 归一化坐标；
  - `content_list`（`mineru.render(..., RenderFormat.CONTENT_LIST)`）：5 条，字段含 `type / text / bbox / page_idx`（标题带 `text_level`）；
  - 规范化分页：客户端从 `middle_json.pages` 按页渲染 `pages`（1 起页号 + 每页 Markdown，空页保留），解析任务层直接按页生成页标记，`parse_job` 快照记录 `page_count`；不再使用 `build_page_map` 做正文文本反查；
  - 模拟缓存命中再次解析耗时约 1.3–1.5 秒，首次约 8.4–10.9 秒（CPU）。
- 当前五环境配置为 `basic`；上述 `standard` 验证用于确认 CPU 服务能力与输出协议，GPU 就绪切 `standard` 前后端仍应按 §六 重新验收。
- GPU（Torch + vLLM）只改变推理引擎与速度/质量，Tasks 输出协议一致，同样不产 `content_list.json`；GPU 机器到位后按 §六补一次对比验收。
- 开发环境联机验证（2026-12-22）：dev 指向 `192.168.29.121:8000` CPU 部署，`/v1/health` 返回 4.4.6、`/v1/tiers` 开放 `flash/basic/standard`；后端按 `.env.dev` 通过 `MineruClient` 解析一页 PDF 成功（请求 `standard` 档、`mineru-4.4.6`，首次约 33 秒）。

### 9.3 仍待部署确认

1. 其余环境解析机内网地址与 `MINERU_API_KEY`（五环境当前 `MINERU_BASE_URL` 已统一为同机服务名 `http://mineru-api:8000`；若某环境 MinerU 在独立机器需替换为内网 IP；生产需开启服务端 `--api-key`）；
2. GPU 镜像（`devops/common-server/Dockerfile.mineru-gpu` + `docker-compose-mineru-gpu.yml`）在独立构建机构建并推送阿里云镜像仓库后，部署机拉取、打 `mineru-gpu:4` alias 并完成 `standard` 档验收；
3. 前端/管理端若需要直接下载 `middle_json.json`，可消费预签名投影中新增的 `middle_json_url`。
