# 22 · 协作与 Git 流程

> 号段：GIT-001–099 ｜ 适用：本仓库（单仓：`backend/` + `frontend/` + `devops/` + 文档）
> 关联：[00-总则](./00-总则.md) 第 7–8 节、`AGENTS.md`、`docs/refactor-roadmap.md`

**章节 ↔ 编号索引**：

| 章节 | 条款 |
| --- | --- |
| 1 分支与提交 | GIT-001–003、GIT-006 |
| 2 本地自检与测试时机 | GIT-004–005、GIT-007 |
| 3 CI/CD、安全与发布 | GIT-008–009、GIT-012–014 |
| 4 文档同步与例外声明 | GIT-010–011 |

---

## 1. 分支与提交

### 【强制】GIT-001 单仓以 `develop` 为唯一常驻集成分支，大改动可开短命分支

> 来源：项目实践 / 团队决策

**规约**：仓库当前主线为 `develop`；日常小改动（单一修复、文档、规范更新）直接提交 `develop`；重构线与跨模块大改动可开 `refactor/<slug>`、`feat/<slug>` 等短命分支，完成后合回 `develop` 并删除源分支。提交前先确认当前分支与工作区状态，不把无关改动混入同一提交。

> **与 `docs/refactor-roadmap.md` 第七节的差异说明**：roadmap 写「每条线开 `refactor/<slug>`，做完合回 `develop`；不直接在 `develop` 上改」。实际执行中 C11–C16 均直接提交在 `develop` 上（小步、单提交、可回退）。本规范把「大改动建议开分支、日常小改允许直推 `develop`」定为当前口径；重构线如按 roadmap 开短命分支，属于对本条款更严格的遵循，不算违反。以本规范为准，roadmap 后续修订时对齐措辞。

**原因**：单人开发下为每个小改动开分支的合并成本大于收益；但跨多文件的重构保留短命分支能隔离半成品状态，与 roadmap 的初衷一致。把矛盾写明避免评审判定不一致。

**正例**：

```bash
git branch --show-current        # develop 或 refactor/<slug>
git status --short               # 确认只包含本次改动
```

**反例**：

```bash
# 在 develop 上把重构拆到第三个文件的半成品直接提交，且混入其他任务改动
```

**执行手段**：人工评审 / 提交前 `git status` 自查。

---

### 【强制】GIT-002 提交信息使用 Conventional Commits，scope 必填、subject 简短中文

> 来源：项目实践

**规约**：提交信息格式：

```text
<type>(<scope>): <subject>
```

- `type` 限定：`feat`、`fix`、`refactor`、`docs`、`chore`、`test`、`perf`、`style`、`build`、`ci`、`revert`；
- `scope` 必填，取模块/域/端名：`kb`、`system`、`voice`、`gsi`、`frontend`、`core`、`devops`、`docs`、`contract`、`standards` 等；
- `subject` 用中文简明描述做了什么，不超过约 50 字，句末不加句号；
- body 可选，用于说明**为什么**与关键取舍；结构性例外的 ADR 编号与 `Standards-Exception` 写在 body（GIT-011）。

提交信息通过临时 UTF-8 文件 + `git commit -F <file>` 写入（避免 Windows 终端中文编码问题），提交后删除临时文件。

**原因**：type/scope 让 `git log --oneline` 可按模块筛选，也是 roadmap 与评审引用的锚点；简短 subject 是标题，细节放 body；中文在 Windows cmd 下易乱码，用文件写入保证 UTF-8。

**正例**：

```text
refactor(kb): 把解析产物装配收进 parse_job 服务
fix(voice): 修正报告评分重复计入同一规则的问题
docs(standards): 新增 docs/standards 规范体系并迁移 coding-standards
```

**反例**：

```text
update
fix bug
重构了一下解析任务相关的一堆代码并且顺便改了几个接口字段和前端页面
```

**执行手段**：人工评审（`git log`）；当前无 commit-msg 钩子（见 IMP-05）。

---

### 【强制】GIT-003 一次提交一件事；不提交临时文件、密钥、日志与生成物

> 来源：项目实践

**规约**：一次提交只包含一个逻辑变更（功能 + 其测试 + 必要文档可同一提交）；以下内容不得提交：

- `.scratch/` 下的临时脚本/输出（除非该文件是明确要入库的 spec/issue 文档）；
- 含密钥的 `backend/env/.env.*` 或任何真实凭据；
- `backend/logs/` 日志、`.pytest_cache/`、`.ruff_cache/`、`node_modules/`、`__pycache__/` 等本地生成物；
- 与本次无关的他人/历史遗留未跟踪目录（例如 `00-document/` 下尚未整理的资料目录，由人决定是否入库）；
- 前端构建产物如非随版本发布需要，不单独提交临时目录。

**原因**：混合提交让回退与 blame 失真；临时文件与密钥入库既有安全隐患又污染仓库体积。

**正例**：

```bash
git status --short
git add backend/app/modules/kb/... backend/tests/modules/kb/...
```

**反例**：

```bash
git add -A     # 把 .scratch 临时文件、未整理资料目录、日志一起提交
```

**执行手段**：提交前 `git status --short` 人工核对；`.gitignore` 兜底。

---

### 【推荐】GIT-006 单人开发不强制 MR/PR 流程，重要变更在提交信息或 ADR 留档

> 来源：项目实践 / 团队决策

**规约**：本项目无强制 MR/PR 与代码评审平台流程；涉及架构取舍、契约字段、目录结构、错误码分段等结构性决策时，先写 ADR（`docs/adr/`）并在提交信息中引用；普通修复在提交 body 说明根因即可。评审由维护者按需发起（如使用 `/code-review`）。

**原因**：单人开发走 MR 流程只有形式成本；把留档要求落在 ADR 与提交信息上，能在无流程时保留决策上下文。

**正例**：

```text
docs(adr): 记录 voice 质检改用手写步骤台账的取舍

ADR-0014
```

**反例**：

```text
# 改了缓存策略不写理由，半年后无人知道为什么
```

**执行手段**：人工评审（涉及结构性变更时检查是否有 ADR）。

---

## 2. 本地自检与测试时机

### 【强制】GIT-004 提交前跑与改动直接相关的增量检查

> 来源：团队决策 / 项目实践

**规约**：提交前在本地执行与改动相关的检查并确认通过（命令清单见 [06-后端-测试](./06-后端-测试.md) BE-501）：

- `python backend/scripts/check_docstrings.py`（任何 `backend/app` 改动；默认只查本次工作区改动）
- `cd backend && ruff check app tests`（任意后端改动）
- 动启动/关停步骤：`pytest tests/core/test_startup.py`
- 动 checkpointer 或生成接缝：`pytest tests/core/test_checkpointer.py tests/modules/kb/test_chat_generation.py`
- 动前端纯逻辑：`cd frontend && npm test`
- 动前端构建配置/依赖：`cd frontend && npm run build`

**原因**：闸门是手动执行的（ADR-0003），增量检查直接对应当前改动风险面；不跑检查会让注释债、启动顺序与打包问题直接进入主干。

**正例**：

```bash
cd backend
python scripts/check_docstrings.py
ruff check app tests
pytest tests/modules/kb/test_parse_job.py
```

**反例**：

```bash
git add -A && git commit -m "..."   # 未跑任何检查
```

**执行手段**：人工执行并确认退出码为 0；评审时抽查。

---

### 【强制】GIT-005 不跑 pytest 全量套件；契约脚本与全量回归由人决定时机

> 来源：团队决策

**规约**：提交前**不跑 `pytest` 全量套件**；全量回归与契约脚本（`tests/contract/run_*.py`，打真实服务与数据库）的执行时机由人决定。验证新代码跑契约脚本必须带 `--fresh`（BE-507）。

**原因**：全量套件含外部依赖与慢用例，每次提交都跑会把自检变成负担；契约脚本打真实环境，放进自动化会引入不稳定与环境耦合。

**正例**：

```bash
# 定向增量
cd backend && pytest tests/modules/kb/test_parse_job.py
# 需要全量/契约时由人另行发起
```

**反例**：

```bash
# 把 pytest 全量或 tests/contract/run_*.py 接入 Jenkins 每次构建
```

**执行手段**：人工执行；评审时确认没有在脚本/CI 中隐式接入全量 pytest。

---

### 【强制】GIT-007 工具配置与依赖变更单独提交并写明理由

> 来源：项目实践

**规约**：修改 `backend/pyproject.toml`、`frontend/package.json`、`pytest.ini`、CI 文件（`Jenkinsfile`/`.gitlab-ci.yml`）或新增任何第三方依赖时，单独提交并在 body 写明动机、影响范围与验证结果；不擅自为顺手修 lint 而引入新依赖或改全局规则（对应缺口先登记 [99-整改项清单](./99-整改项清单.md)）。依赖版本策略：`backend/pyproject.toml` 采用「下限取实测稳定版、上界只防大版本破坏、精确版本由 lock 复现」的约束。

**原因**：工具/依赖变更影响全员环境与构建结果，混在业务提交里难以单独回退与评审；依赖版本口径写明后避免随意钉死或放宽。

**正例**：

```text
chore(frontend): 新增 clean.mjs 精确清理构建目录

影响：只在 clean 脚本调用；已跑 npm run build 验证
```

**反例**：

```text
refactor(kb): 重构解析任务并升级 ruff（未说明版本与规则变化）
```

**执行手段**：人工评审（配置/依赖文件的 diff）。

---

## 3. CI/CD、安全与发布

### 【推荐】GIT-008 CI/CD 边界：流水线当前只负责部署，质量门禁手动执行

> 来源：团队决策（ADR-0003）

**规约**：`Jenkinsfile` 与 `.gitlab-ci.yml` 当前职责是部署（Jenkins 手动触发单 stage `deploy-app`，传 `--env` 给 `devops/scripts/00-deploy-all.sh`；GitLab 流水线默认 `when: never`）。质量检查（docstring、ruff、前端测试）由本地手动执行，不挂 CI（当前缺口见 IMP-06）。若后续增补质量 stage，须先评估「不与应用发布耦合」的原则并写 ADR，再修改本规范与附录。

**原因**：把 lint/注释格式不合规与发布阻断绑在一起，会出现一次格式问题挡住线上修复；ADR-0003 已将手动闸门定为有意取舍。

**正例**：

```text
发布前：本地跑增量检查 + 由人决定是否全量/契约回归；CI 负责构建镜像与部署
```

**反例**：

```text
# 未经 ADR 在 Jenkinsfile 添加 lint stage 阻断 deploy
```

**执行手段**：人工评审（CI 文件改动对照本条款与 ADR）。

---

### 【强制】GIT-009 凭据、口令、token 禁止硬编码进仓库与 CI 文件

> 来源：项目实践 / 团队决策

**规约**：`Jenkinsfile`、`.gitlab-ci.yml`、`devops/` 脚本、文档、代码中不得出现真实口令/密钥/token/私有地址凭据；部署所需凭据必须走平台凭据管理（Jenkins Credentials / 执行机预登录 / 环境变量注入），CI 文件只引用凭据 ID 或变量名。发现已入库凭据立即移出并轮换。

**原因**：CI 文件随仓库分发/复制，硬编码凭据等于公开泄露。**已知现状缺口**：`Jenkinsfile` 的 `environment` 块中硬编码了镜像仓库凭据（详见 [99-整改项清单](./99-整改项清单.md) IMP-03 P0），修复前该文件不得再扩散抄写。

**正例**：

```groovy
withCredentials([usernamePassword(credentialsId: 'harbor-registry', usernameVariable: 'REG_USER', passwordVariable: 'REG_PASS')]) {
    sh 'docker login -u "$REG_USER" -p "$REG_PASS" ...'
}
```

**反例**：

```groovy
environment { REGISTRY_PASSWORD = '硬编码口令' }
```

**执行手段**：提交前 `rg -n "PASSWORD|SECRET|TOKEN" Jenkinsfile .gitlab-ci.yml devops backend/env` 人工确认无真实值；人工评审。

---

### 【推荐】GIT-012 发布与环境矩阵：部署走 devops 脚本，发布前核对种子与手工 SQL

> 来源：项目实践

**规约**：部署环境为 `dev`/`test`/`uat`/`prod`（配置来自部署挂载的 `/home/env/` 下 `.env.<env>`，`backend/env/.env.<env>` 为模板/唯一配置来源，不入库密钥）；部署通过 `devops/scripts/00-deploy-all.sh <env>`（由 Jenkins/GitLab 或人工触发）执行；发布前核对本次是否涉及种子 JSON 变更（`backend/sql/*.json`）与手工 patch SQL（`backend/sql/patch_*.sql`），需在发布说明中列明并确认已执行；单镜像单容器，前端随镜像构建并由 FastAPI `/ui` 同源托管。

**原因**：项目无迁移工具（DB-009），表结构变更与种子初始化不随镜像自动完成，发布前不核对就会出现「接口 503/缺列」；环境配置挂载与镜像分离，模板与真实配置要明确区分。

**正例**：

```bash
bash devops/scripts/00-deploy-all.sh test
# 发布前确认：本次无新增 patch SQL；种子未变更
```

**反例**：

```bash
# 改了 model 新增列直接部署，未准备 ALTER 脚本
```

**执行手段**：人工评审（发布说明与 `backend/sql/` 变更）。

---

### 【强制】GIT-013 禁止破坏性 Git 操作，不擅自丢弃他人或历史改动

> 来源：项目实践 / 安全基线

**规约**：禁止对共享/保护分支 `push --force`；禁止 `reset --hard`、`checkout --`、`clean -f` 等丢弃工作区改动的操作（确需清理须先确认改动归属并征得同意）；回滚已提交内容使用 `git revert`；不修改 git 全局配置；不跳过 hooks（`--no-verify` 等）除非明确要求。

**原因**：破坏性操作不可恢复，会丢失未提交的设计与修复；单人仓库也存在多窗口与多工具并发改动的风险。

**正例**：

```bash
git revert <commit>
git stash push -u -m "..."   # 暂存而非丢弃
```

**反例**：

```bash
git reset --hard origin/develop
git clean -fdx
```

**执行手段**：人工执行约束；操作前 `git status` 确认。

---

### 【推荐】GIT-014 工作区未跟踪资料目录由人决定入库，不顺手打包提交

> 来源：项目实践

**规约**：工作区可能存在尚未整理的资料目录（例如 `00-document/` 下新增的需求/交流资料），默认不随代码提交一起入库；需要入库时单独提交并说明来源与用途。`git status` 中的未跟踪项应能解释来源。

**原因**：资料目录体积大、可能含外部交流原件，混入代码提交会膨胀仓库并带入非公开信息。

**正例**：

```bash
git add backend/... docs/standards/...
# 00-document/ 下未整理目录保持未跟踪，由人决定
```

**反例**：

```bash
git add -A   # 把未整理的资料原件一起提交
```

**执行手段**：提交前 `git status` 人工核对。

---

## 4. 文档同步与例外声明

### 【强制】GIT-010 文档、引用与规范同步更新，删除/移动文件必须全仓改指针

> 来源：项目实践

**规约**：修改接口/契约/架构决策时，同提交更新对应规范、ADR 与 README 引用；删除或移动文档/目录时，同提交在全仓更新所有引用（`AGENTS.md`、`README.md`、`docs/refactor-roadmap.md`、ADR、脚本注释与输出文案），不得留下失效路径。规范正文的唯一真源是 `docs/standards/`，其它文档只引用不复写规则正文（00-总则第 3 节单一真源）。

**原因**：失效指针会让读者按旧路径找文档、误解规则；规范复制两份后必然漂移。

**正例**：

```text
删除 docs/coding-standards.md 时同步更新：
AGENTS.md、README.md、docs/refactor-roadmap.md、docs/adr/0003、backend/scripts/check_docstrings.py
```

**反例**：

```bash
git rm docs/coding-standards.md   # 其他 5 处引用仍指向旧路径
```

**执行手段**：`rg -n "<旧路径或旧文件名>" .` 人工核对 0 残留；人工评审。

---

### 【强制】GIT-011 例外声明：`Standards-Exception` 写在提交 body，结构性例外先写 ADR

> 来源：团队决策 / 00-总则第 7 节

**规约**：确需违反【强制】条款时，在提交信息 body 追加一行：

```text
Standards-Exception: <条款ID> <原因> <补偿措施>
```

例如 `Standards-Exception: BE-008 第三方库调试需要临时打印 已建 issue 并在发布前移除`。例外只对当次提交生效。涉及目录结构、响应体字段、错误码分段、时间/ID 契约、数据库表结构等结构性调整的，必须先写 ADR（`docs/adr/`）再修改规范，不允许以「临时例外」绕过。

**原因**：例外可追溯且带补偿措施，避免「先违反再说」；结构性调整影响面大，必须有留档决策。

**正例**：

```text
fix(voice): 兼容历史回调缺少字段

Standards-Exception: BE-401 旧回调数据无业务语义 已在映射层记录 warning 日志
```

**反例**：

```text
# 直接违反规范且不声明、不补 ADR
```

**执行手段**：人工评审（提交信息 body 与 diff 对照规范检查）。

---
