# 服务大脑 AI 项目 Bug 处理说明

每个 bug 使用 TAPD 的 bug id 作为二级标题，子标题统一按以下结构记录：

- 基本信息
- 现象与复现
- 排查过程
- 定位结论
- 代码定位
- 修复方向与状态

---

## 1152751166001000230

【业务平台-座席端-知识库】问题回答后，刷新页面，回答得内容会丢失（该问题导致无法验证二次点踩得逻辑）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000230 |
| 环境 | sit |
| 严重程度 / 优先级 | serious / high |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-22 17:25:12 |

### 现象与复现

在座席端「知识库」问答页面中，问题回答完成后刷新页面，原本带引用的 AI 回答变成：

> 该回答的知识依据已不可用，请重新提问。
> 未召回可见知识，请勿按未经验证步骤操作。

未带引用的回答仍正常显示。由于回答正文被替换，无法对该回答进行二次点踩验证。

按 bug 截图记录的复现路径：

1. 使用 `test-zx` 登录座席端知识库；
2. 在会话中提问「搜索标题为孙相关得文档」「孙」等；
3. 得到引用文档「孙」的 AI 回答后刷新页面。

### 排查过程

核对 sit 环境数据库：

1. 用户 `test-zx` 的会话「对话」和「孙」中，AI 回答的正文、引用来源和依赖关系都完整保存在消息表里，没有丢失。
2. 出问题的回答都引用了文档「孙」第 100 版。测试过程中该文档再次经过审批发布，当前生效版本变为第 101 版（GSI 侧约 17:15 切换，AI 侧约 17:31 同步）。
3. 两版内容实质一致：内容哈希相同，14 个切片摘要一致，差异仅在有效期、lockVersion 等元数据。
4. 当前查询历史时，引用「孙」的回答全部被判为内容不可见；同一会话中引用另一篇未变更知识的「api」回答仍正常可见，与截图表现一致。

### 定位结论

不是回答未落库，也不是刷新丢失前端状态。原因是：后端查询历史消息时，会逐条校验回答所依赖的知识版本是否仍为当前生效版本；文档「孙」被重新发布后生效版本切换，引用旧版本的回答被判为“知识依赖已失效”，按规则整条隐藏正文与引用，座席端因此显示「该回答的知识依据已不可用，请重新提问。」。

值得注意：本次属于“内容未变化、仅元数据变化”的重新发布，也会触发旧回答失效；此外 GSI 侧与 AI 侧版本同步存在时间差，可能提前触发同样现象。

### 代码定位（修复前）

- `backend/app/modules/kb/chat/service.py` `KbChatService.history` / `dependency_visibility`：修复前逐条校验发布单元授权与当前生效版本，任一失效则整条消息隐藏
- `backend/app/modules/kb/publication/crud.py` `effective_pointers`：修复前读取发布单元当前生效版本用于比对
- `backend/app/modules_api/kb/chat/service.py` `_history_message` / `_visible_result`：不可见时仅返回 `content_visible=false` 与 `reason=SOURCE_UNAVAILABLE`，不返回正文和引用
- 需求依据（内部需求编号，非 GSI 手册编号）：`00-document/01-服务大脑AI项目需求与架构文档/02-项目需求.md:183` FR-RAG-08（原条款要求依赖失效整条隐藏，本次已按产品口径修订）
- 契约对应口径：`01-知识平台与AI接口对接说明-v3.md:208`（历史知识依赖都要可访问，撤权后的历史正文/引用不能泄漏）、`:2332`（历史逐条按最新知识授权过滤）、`:2388`/`:2390`/`:2410`（`content_visible=false` 不返回正文，`reason=SOURCE_UNAVAILABLE`）、`:1679`（删除后历史回答依赖该内容时不再展示）

### 最终口径与处理结果

**产品确认口径（取代此前口径 B）：历史对话完全不可变**——之前的对话是什么就保持什么，引用的旧版本知识文档也保持不变；知识版本切换、停用、删除、授权变化均不影响历史展示；引用里的原文预览固定到引用时的版本。

已改内容：

1. `#10` 历史消息：不再按知识版本/授权重判隐藏，按落库快照原样返回正文、引用与来源依赖；`#15` 结果回查同步放宽（仅会话清空/删除仍隐藏）。
2. 引用预览：`preview_url` 携带 `revision`，预览接口支持 `revision` 查询参数，固定读取该历史版本的归档 PDF/来源，不回落当前版本；已落库旧引用同样按引用时的版本号生成预览路径。
3. 移除原 `dependency_visibility` / `effective_pointers` 逻辑及对应单测，新增历史快照与旧版本预览单测。
4. 内部需求 FR-RAG-08 与表结构说明已按新口径修订；SSE 对接规范已补充 `revision` 预览参数。

待对齐：

- GSI 侧“展示前复核 source_snapshots”及旧版预览代理需同步支持 `revision` 透传，并确认旧版本/已删知识历史引用仍展示（与手册 `:208` 等条款冲突，需要产品与 GSI 对齐后修订契约）。
- 本次为本地代码修改，尚未部署 sit / 未做真实服务回归；需 GSI 侧同步后验证座席端刷新恢复原回答与旧版预览。

---

## 1152751166001000222

【业务平台-座席端-知识库】AI询问“赵”，回答没有查询到内容，实际已经拉取到相关文档，并且名称完全符合

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000222 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-22 10:23:18 |

### 现象与复现

在座席端知识库向 AI 提问「赵」，AI 回答：

> **结论：** 根据现有参考资料 [1]，仅出现了“赵”这个字，未包含任何关于“赵”的定义、规则、操作步骤或背景说明，因此无法基于现有资料给出解答。

下方「参考资料」显示文档「赵」，摘要/引用片段为三行重复的 `ABCDEFGHIJKLMNOPQRSTUVWXYZ`。报告人认为已经拉取到名称完全匹配的文档，但 AI 仍回答没有内容。

### 排查过程

核对与截图一致的库数据：

1. 会话标题为「测试」，提问「赵」后 AI 回答引用了文档「赵」，回答内容与截图一致。
2. 文档「赵」的知识编号为 KB-0000141，来源文件名显示为「验证脚本.docx」，其当前切片正文只有三行重复字母：
   `ABCDEFGHIJKLMNOPQRSTUVWXYZ\n\nABCDEFGHIJKLMNOPQRSTUVWXYZ\n\nABCDEFGHIJKLMNOPQRSTUVWXYZ`，没有关于“赵”的任何说明文字。
3. 本次问答的检索指标为命中 1 条证据、最高相关度 0.8235，检索本身已经正确命中该文档并送入模型。
4. 该发布单元当前已停用（inactive），但提问时处于生效状态，问答链路正常返回了引用。

### 定位结论

不是检索未命中，也不是回答链路丢失内容。文档「赵」的正文本身就是占位字母，没有承载实质信息；模型看到切片后如实说明“仅有赵字和三行字母，无法给出实质解答”，行为符合预期。属于 UAT 测试数据内容为空/占位导致的“看起来答非所问”，无需修改问答代码。

### 代码定位

- 检索命中与证据组装：`backend/app/modules/kb/chat/service.py` `KbChatService._retrieve`
- 生成与引用投影：`backend/app/modules/kb/chat/turn.py`、`backend/app/modules/kb/chat/prompt.py`

现场数据不是代码缺陷；若要改变结果，需要维护该文档正文（补充真实内容）而不是调整检索/生成逻辑。

### 修复方向与状态

- 结论：非代码缺陷，已确认按“测试数据问题”关闭。
- 处理建议：在 UAT 清理/补充「赵」文档正文；如果产品希望“命中标题即可回答标题本身”，需要另行明确产品口径，当前不建议为此放宽无依据拒答规则。
- 状态：已解决（TAPD 已流转至已解决，待报告人验证；按测试数据问题口径处理）。

---

## 1152751166001000205

【业务平台-座席端-知识库】AI回答显示3个文件，点踩详情页面，只拉取到1个文件

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000205 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-21 14:51:22 |

### 现象与复现

会话「回答3个文件，实际拉取1个文件的BUG」中提问「数据」，AI 回答下方展示了 3 条参考资料，标题均为「测试数据」，编号为 1、2、3；点击踩并打开「提交反馈」详情页后，反馈来源下拉框只显示 1 个来源：

> [1] 测试数据（KB-0000106 · 文档）

### 排查过程

核对数据：

1. 该轮回答的引用列表中确实有 3 条引用，分别指向 3 个不同的发布单元记录，但 3 条的 `resource_id` 完全相同，均为文档 KB-0000106「测试数据」。
2. 文档 KB-0000106 在库中存在 4 个处于 active 的发布单元（分别对应不同团队），当前生效修订为 67、68、69、70；本轮引用了其中的 67、68、69 三个发布单元。
3. 三个切片内容都只有「测试」占位文本，因此 AI 回答仅说明“参考资料均为测试数据占位内容，无法回答数据指什么”。
4. 反馈详情页的来源列表按知识资源（文档 KB 编号）去重，同一文档只展示 1 个来源；而 AI 侧按发布单元逐条输出引用，没有按资源去重。

### 定位结论

同一份文档被多个团队发布时，在 AI 侧会生成多个发布单元；检索证据组装和引用投影没有按 `resource_id`（或知识编号）去重，导致同一文档的多个发布单元被当作 3 条独立证据/引用展示。反馈页按文档资源去重后只剩 1 个，造成两边数量不一致。回答显示“3 个文件”实际是同一文档的 3 个团队发布单元，不是 3 份不同文件。

### 代码定位

- 检索候选与每发布单元限流：`backend/app/modules/kb/retrieval/service.py` `_cap_per_publication`、`natural_language_search`
- 证据去重：`backend/app/modules/kb/chat/service.py` `_dedupe_resource_publications`、`KbChatService._retrieve`
- 证据组装与编号：`backend/app/modules/kb/chat/service.py` `KbChatService._retrieve`
- 引用投影：`backend/app/modules/kb/chat/turn.py` `_project_citations`
- 管理端/契约引用输出：`backend/app/modules_api/kb/chat/service.py` 的引用与 `source_snapshots` 投影

### 修复方向与状态

已按推荐方案修复（本地代码）：

1. 在 `KbChatService._retrieve` 中增加 `_dedupe_resource_publications`：检索命中按 `(resource_type, resource_id)` 锁定排序最前的发布单元，只保留该发布单元的切片命中，丢弃同一资源的其他团队发布单元；同一发布单元内的多个切片命中保留，不影响现有按切片引用和回答的行为。
2. 新增纯函数单测 `test_dedupe_resource_publications_keeps_best_publication_chunks` 与数据库集成用例 `test_chat_ask_dedupes_duplicate_publications_of_same_resource`，校验同一资源多个发布单元只产生 1 条引用、且保留排序最前发布单元。
3. 本地已通过 `check_docstrings.py`、`ruff` 与新增单测/`test_chat_turn.py`；数据库集成用例依赖测试库，待有库环境执行。

状态：已解决（TAPD 已流转至已解决，待报告人验证）。

---

## 1152751166001000181

【业务平台-座席端/管理端-知识库】AI提问：“回归”，回答的结果不够完整，需要将所有涉及回归的知识都检索出来（AI强化）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000181 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 创建时间 | 2026-12-17 15:55:07 |

### 现象与复现

在会话中提问「回归」，AI 回答仅引用了参考资料 [1] 文档「回归」，并说明该文档正文只有“回归”和重复字母，无法给出实质解答；同时右侧「最新知识」列表里还有「回归07」「回归02」「知识回归验证1445」「回归没有文件」「回归作息退回验证」「1218回归01」「回归测01」等多篇标题或内容涉及“回归”的知识。报告人期望将所有涉及“回归”的知识都检索出来。

### 排查过程

核对数据：

1. 该轮（会话「排序」，提问「回归」）检索指标为 `evidence_count=1`、`top_score=0.788`、`retrieve_ms=32640`，检索只产出了 1 条证据。
2. 当时生效且标题/摘要/切片中含“回归”的发布单元有十余个：回归、回归02、回归07、知识回归验证1445（两个发布单元）、回归没有文件、回归作息退回验证、回归测01、1218回归01（两个发布单元）、隔离回归1210远程办公连接指南，以及 FAQ「QA1210 隔离回归，在哪里查看知识审批进度？」等。
3. 其中多数回归文档的切片正文只是占位字母 `ABCDEFGHIJKLMNOPQRSTUVWXYZ...`、「1」或脚本片段，正文与“回归”没有实质语义；只有「回归作息退回验证」正文是岗位交接模板（20 个切片），标题与内容不匹配。
4. 检索链路先做关键词 + 向量召回并 RRF 融合，取前 `SEARCH_RERANK_WINDOW=10` 条进入精排，最后用 `KB_RERANK_RELATIVE_RATIO=0.6` 相对闸门裁掉低于 `top1 × 0.6` 的结果。top1 精确命中「回归」占位切片得 0.788 后，其余文档因正文是占位内容、精排分数低于 0.4728 被裁掉，最终只剩 1 条；问答上限 `KB_RERANK_TOP_N=8` 也没有机会填满。

### 定位结论

不是单次检索失败，而是现有问答检索策略面向“精准回答单点问题”：短词/宽泛词只保留精排头部高相关片段，长尾中标题命中的文档会被相对分闸裁掉；再叠加 UAT 中大量“回归”文档正文为占位字母/无关模板，精排无法给出高分，最终只返回 1 条。需要做的是检索增强（或数据治理），不是简单加大一个阈值就能稳定满足“列出所有涉及某词的知识”。

### 代码定位

- 检索融合、精排窗口与相对闸门：`backend/app/modules/kb/retrieval/service.py` `_rerank`、`_cap_per_publication`、`natural_language_search`
- 检索策略配置：`backend/app/config/setting.py` `SEARCH_RERANK_WINDOW`、`SEARCH_MAX_PER_PUBLICATION`、`KB_RERANK_TOP_N`、`KB_RERANK_RELATIVE_RATIO`、`KB_RERANK_MIN_SCORE`
- 问答证据数量上限：`backend/app/modules/kb/chat/service.py` `KbChatService._retrieve`（传入 `limit=max(1, KB_RERANK_TOP_N)`）

### 修复方向与状态

已按推荐方案修复（本地代码）：

1. **短关键词/枚举类查询增强**：新增 `is_broad_query` / `_broad_keywords` 识别短关键词（单 token 且不超过 `SEARCH_BROAD_QUERY_MAX_CHARS`，如「回归」「成员」）及「列出所有/涉及/有哪些」类枚举问句；宽泛查询优先走关键词与标题/摘要通道，跳过精排相对闸门，按标题命中优先、关键词分次之排序，返回上限由 `KB_RERANK_BROAD_TOP_N` 提升到 20，并按 `SEARCH_BROAD_PER_PUBLICATION=1` 控制每发布单元只占一片，让证据位覆盖更多文档。
2. **标题命中兜底**：新增 `KbSearchCRUD.title_candidates` 按发布单元标题/摘要检索命中文档（与正文通道共用授权、生效指针、租户与状态过滤），`_broad_ranked` 将与查询词匹配的标题/摘要文档排在仅有正文命中的候选之前，避免正文为占位模板、精排分低时被相对闸门整体裁掉。
3. **测试补充**：新增宽泛查询识别、枚举问句关键词抽取、标题优先与每发布单元限流纯函数用例，以及宽泛查询列出多篇标题命中文档的数据库用例；本地通过纯函数单测、`check_docstrings.py`、`ruff`，数据库集成用例需有测试库时执行。
4. **后续数据/产品事项**：UAT 中大量“回归”文档正文仍为占位字母或无关模板，需清理或补充真实内容；跨文档枚举是否作为独立产品能力仍需与产品确认。宽泛查询返回的证据分数是关键词相对分而非精排绝对分，问答层会按降级证据固定走充分性二判，避免无关内容直接进入回答。

状态：已解决（TAPD 已流转至已解决，待报告人验证；UAT 占位数据需治理）。

---

## 1152751166001000163

【业务平台-座席端-知识库】AI提问：“成员”，拉取到的信息与实际信息不符，来源也不对

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000163 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-16 14:16:45 |

### 现象与复现

在知识库提问「成员」，AI 回答：

> 根据资料，阿斯利康的“成员”相关信息仅提及员工总数这一项……全球约有61500名员工……

引用来源为文档「测试-04知识」。但「最新知识」列表中同时存在 FAQ「怎么查找部门成员」（FAQ-0000189），报告人认为应命中该 FAQ，而不是阿斯利康文档。

### 排查过程

核对数据与授权链路：

1. 会话「排序」中提问「成员」确为 2026-12-16 06:10 UTC 的问答；该轮引用文档「测试-04知识」，切片内容为阿斯利康公司简介，正文只出现“员工”而非“成员”。
2. FAQ「怎么查找部门成员」编号 FAQ-0000189 状态为 Published，已同步为发布单元并生成切片；但该 FAQ 的答案正文当前为 `<p>测试-查找-测试</p>`（UAT 测试占位数据）。
3. 当前检索授权实现 `SbpKmDocPublicationService._visible_authorized_ids` 只查询 `sbp_km_doc_publication`（文档发布表）及 `sbp_km_doc` / `sbp_km_doc_record`，没有查询 `sbp_faq_publication` / `sbp_faq` / `sbp_faq_record`；因此所有 FAQ 发布单元都不在 `authorized_publication_ids` 返回集合里。
4. 检索层的 `_candidate_filters` 会按授权发布单元集合硬过滤，FAQ 发布单元虽然切片表里有数据，也会被直接过滤掉，永远无法被问答召回；用户只能召回当前可见的文档「测试-04知识」，模型只能基于该文档回答。

### 定位结论

存在真实代码缺口：**FAQ 未纳入检索授权**。契约要求授权链同时匹配文档发布表和 FAQ 发布表，并优先使用 FAQ 的 `access_rules_json`（缺省才读 `record.snapshot_json`）；当前实现只覆盖文档，FAQ 永远不可检索。除此之外，UAT 中该 FAQ 正文本身也是“测试-查找-测试”占位内容，即使修复授权，也需要补真实 FAQ 内容才能回答“怎么查找部门成员”。

### 代码定位

- 授权实现：`backend/app/modules_gsi/km/doc_publication/service.py` `_visible_authorized_ids` / `list_authorized_publication_ids` / `authorize_publications`
- 候选取数 SQL：`backend/app/modules_gsi/km/doc_publication/crud.py` `list_authorized_candidates`（只 JOIN `sbp_km_doc_publication`）
- FAQ 发布模型（当前仅管理端查询用）：`backend/app/modules_gsi/faq/faq_publication/`
- 契约依据：`00-document/01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md`（FAQ 候选 SQL 与 access_rules_json 优先级说明）
- 检索授权过滤：`backend/app/modules/kb/retrieval/service.py` `authorized_publication_ids`、`crud.py` `_candidate_filters`

### 修复方向与状态

已按推荐方案修复（本地代码）：

1. **FAQ 发布单元纳入授权**：`SbpKmDocPublicationCRUD.list_authorized_candidates` 在原有文档候选之外联查 `sbp_faq_publication` + `sbp_faq` + `sbp_faq_record`，过滤 `sbp_faq.deleted=0`、`status NOT IN ('Archived','Unpublished')`，按 `team in 用户团队` 取候选；生效规则按契约优先 `access_rules_json`（去空白后非空），为空才回落到 `record.snapshot_json`。
2. **复用现有可见判定**：FAQ 候选与文档候选合并返回给 `SbpKmDocPublicationService._visible_authorized_ids`，统一走 `resolve_effective_rule` / `is_rule_visible` 判定 `invisibleTeams` 与 `expireAt`；`AuthorizedCandidate` 增加 `resource_type` 标记（FAQ 为 `faq`），检索层 `KbChunkModel` / `KbPublicationModel` 已支持 `resource_type='faq'`，无需改检索 SQL 主体。
3. **测试补充**：新增 FAQ 与文档候选合并授权、`invisibleTeams` 命中拒绝、`expireAt` 过期拒绝等纯函数用例；本地通过纯函数单测、`check_docstrings.py`、`ruff`，数据库集成用例需有测试库时执行。
4. **后续事项**：UAT 中 FAQ-0000189「怎么查找部门成员」当前答案正文仍是 `<p>测试-查找-测试</p>` 占位内容，需补充真实答案后才能问答命中；管理端调试台/引用预览/历史消息若需展示 FAQ 主题与来源信息，后续再按统一授权入口同步确认。

状态：已解决（TAPD 已流转至已解决，待报告人验证；FAQ 占位正文需补真实内容）。

---

## 1152751166001000155

【业务平台-座席端-知识库】AI提问：输入“诺华制药”；回答没有任何消息，此时不应该提供参考资料或者依据（提供的资料没有意义）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000155 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-16 11:06:09 |

### 现象与复现

在知识库输入「诺华制药」，AI 回答：

> 根据现有资料，无法获得关于诺华制药的任何信息。参考资料仅涉及阿斯利康公司及其相关业务 [1]。

回答下方仍展示参考资料「测试-04知识」（阿斯利康公司简介）。报告人认为既然回答没有任何关于“诺华制药”的信息，就不应该展示无意义的参考资料。

### 排查过程

核对数据与链路：

1. 会话「诺华制药」中该轮提问时间为 12-16 03:02 UTC，回答正文与截图一致，引用列表包含 1 条「测试-04知识」。
2. 轮次指标显示 `evidence_count=2`、`top_score=1.0`、`retrieve_ms=316ms`；检索耗时只有 316ms，说明当时精排服务未生效/超时降级，使用 RRF 融合序；降级分支不做绝对相关度闸门，且 top1 的 RRF 相对分归一后固定为 1.0，因此不相关的「测试-04知识」通过了闸门进入证据。
3. 生成阶段模型如实回答“无法获得关于诺华制药的任何信息”，但为了解释参考资料范围引用了 `[1]`；当前 `turn.py` 只在“证据为空”时把引用清空，只要正文出现合法 `[n]` 就会保留对应引用，`no_evidence` 仍为 false。
4. 当前 `KB_GRADE_JUDGE_ENABLE=false`（UAT/SIT 配置均关闭），灰区二判没有开启，无法在生成前拦下这类“过线但实际不相关”的证据。
5. 后续同一账号在 12-18、12-21 再次提问「诺华制药」时返回“未找到足以回答的依据”、引用为空，说明当检索/精排返回空证据时会正确拒答；本次问题出在降级召回将不相关文档当成证据放行。

### 定位结论

问题由两点叠加：

1. 检索降级（精排未生效）时使用 RRF 相对分作为 `score`，top1 恒为 1.0 且不走绝对相关度闸门，导致明显不相关的文档被当作有效证据；
2. 生成阶段对“无实质回答/资料不足”没有清理引用的规则：模型即使回答“无法获得关于诺华制药的信息”，只要正文写了 `[1]` 就仍输出参考资料，违反“无依据不应提供参考资料”的产品预期。

### 代码定位

- 检索降级分支与精排标记：`backend/app/modules/kb/retrieval/service.py` `_rrf_fuse`、`_rerank`、`natural_language_search`；`backend/app/modules/kb/retrieval/schema.py` `SearchResult.reranked`
- 证据与二判：`backend/app/modules/kb/chat/schema.py` `ChatEvidence.reranked`；`backend/app/modules/kb/chat/service.py` `_dedupe_resource_publications`、`_retrieve`、`_insufficient`
- 相关度闸门与配置：`backend/app/core/chat/rerank.py` `grade`；`backend/app/config/setting.py` `KB_GRADE_JUDGE_ENABLE`、`KB_GRADE_JUDGE_TOP_SCORE`、`KB_RERANK_MIN_SCORE`、`KB_RERANK_RELATIVE_RATIO`
- 引用投影与拒答：`backend/app/modules/kb/chat/turn.py`（判为不足时走无证据拒答，固定 `NO_EVIDENCE_ANSWER`、清空 citations、`no_evidence=true`、`finish_reason=no_evidence`）；`backend/app/core/chat/cite.py` `sanitize_citations` / `cited_indexes`
- 测试：`backend/tests/modules/kb/test_chat_grade.py`、`backend/tests/modules/kb/chat_support.py`

### 修复方向与状态

已按推荐方案修复（本地代码）：

1. **标识精排降级**：`SearchResult` 新增 `reranked`，`natural_language_search` 在精排跳过/不可用降级时标记为 `false`；`ChatEvidence` 同步携带该标记，区分“精排绝对相关度”与“RRF 相对分（top1 恒为 1.0）”。
2. **降级路径固定二判**：`KbChatService._insufficient` 对 `reranked=false` 的证据固定调用 `judge_sufficiency`，不再依赖 `KB_GRADE_JUDGE_ENABLE` 开关或 `top_score` 阈值判断；判为不足时由 `turn.py` 转无证据拒答，返回固定拒答话术、`no_evidence=true`、`finish_reason=no_evidence`、`citations=[]` 与空 `source_snapshots`。精排生效时仍保持原有“开关 + 灰区阈值”的触发条件。
3. **不采用文本关键字后处理**：拒答时不提供参考资料的约束通过生成前充分性二判落实，避免用“无法/未找到”等关键字误伤正文中正常出现“资料未提及……”的合法回答；二判场景不可用/失败时仍按既有方案 fail-open，不影响问答可用性。
4. **测试补充**：新增降级必判（开关关闭、`top_score=1.0` 仍判且判定不足转拒答清引用）、精排高分不额外判、以及 `test_chat_grade.py` 端到端数据库用例；本地通过纯函数单测、`check_docstrings.py`、`ruff`，数据库集成用例需有测试库时执行。

状态：已解决（TAPD 已流转至已解决，待报告人验证）。

---

## 1152751166001000137

【知识平台- 知识管理-文档管理】选择上传文档录入知识，文档解析后，第一张解析图无效，建议删除（AI问题）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000137 |
| 环境 | uat |
| 严重程度 / 优先级 | prompt / low |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 创建时间 | 2026-12-15 13:11:01 |

### 现象与复现

上传「岗位工作交接知识文档.docx」录入知识，解析后知识详情界面（文档名显示「交接文档」）的切片列表中，第一条 Chunk 只有一个占位的「1.」，正文为空；第二条才是「岗位工作交接知识文档」标题与正文。

### 排查过程

核对解析产物：

1. 该文档在 12-15 提交解析（解析链路当时为旧版公网 MinerU，`mode=precise`、模型 `vlm`），解析产物共有 21 个切片。
2. 第一个切片内容为空字符串，`page_from=1`、`page_to=1`、`token_count=8`；第二个切片内容才是 `# 岗位工作交接知识文档 ...`。
3. 同一解析步骤 `extract` 输出的原文以 `<<<PAGE 1>>>` 开头，紧接页首标题；切片阶段把页标记单独切成一个分片，旧版 `build_result_chunks` 没有丢弃“剥离页标记后为空”的分片，于是落成了空的第 1 条切片。
4. 代码库已在 2026-12-21 的提交 `6defb4d` 修复该问题：`build_result_chunks` 对剥离页标记后无正文的切片不再占用 `seq`，并重新编号保持连续；该提交同时提到“UAT 库最近 50 条解析产物中 14 条命中同一模式，存量任务需部署后重跑切片步骤”。
5. 当前库中新旧任务产物仍能看到该空切片，说明 UAT/SIT 部署版本尚未包含修复，或存量解析结果未重跑切片。

### 定位结论

页标记 `<<<PAGE 1>>>` 单独成片且未过滤，导致空切片占用了第 1 条 seq。属于解析切片投影问题，不是模型解析不出来；代码已在 `6defb4d` 修复，需部署后对存量文档重跑切片/重新解析即可生效。

### 代码定位

- 切片投影：`backend/app/modules/kb/parse_job/pipeline.py` `build_result_chunks`（新增空内容跳过与 `seq=len(rows)+1` 重编）
- 页标记逻辑：`backend/app/modules/kb/parse_job/page_marks.py`
- 回归用例：`backend/tests/modules/kb/test_parse_job.py`
- 关联提交：`6defb4d fix(parse): 页标记紧挨标题起头时不再产出空切片`

### 修复方向与状态

- 代码修复：已完成（`6defb4d`），无需新增改动。
- 部署与数据：需部署包含该提交的版本，并对已解析的「交接文档」等存量文档重跑切片步骤或重新解析；重跑后第 1 条为空切片会消失，标题正文成为第 1 条。
- 验证：部署后重新解析「岗位工作交接知识文档.docx」，确认知识详情不再出现内容为空的第 1 条 Chunk。
- 状态：已解决（TAPD 已流转至已解决，待重跑验证）。

---

## 1152751166001000133

【知识平台- 知识管理-文档管理】选择上传文档录入知识，文档解析后，解析文件出现多余内容（AI问题）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000133 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-au |
| 创建时间 | 2026-12-15 09:13:16 |

### 现象与复现

上传「API文档.docx」（知识编号 KB-0000087，知识标题「测试-API接口」）解析后，知识详情的切片内容里出现多余的 Markdown 代码围栏：

- 第 1.4 节「Postman 配置步骤」中，列表项被包在 ```` ```txt ... ``` ```` 围栏里；
- 第 1.5 节「成功响应」切片显示 ```` ```json ````、```` ```txt ```` 等围栏标记；
- 切片正文与页面原文不一致，夹带原始围栏符号。报告人说明这是共通问题，希望全量修改。

### 排查过程

核对解析产物（解析任务为 12-15 08:40 提交，旧公网 MinerU `precise/vlm` 输出）：

1. `extract` 步骤输出的原始正文中已经包含 ```` ```txt ```` 包裹的列表项：
   `1.4 Postman 配置步骤` 下只有第 1、2 条被围栏包住，第 3~5 条是普通文本；第 1.5 节也有 ```` ```txt ```` / ```` ```json ```` 围栏。
2. 切片阶段的块化策略把围栏代码当作原子块原样保留（设计上不拆代码块），因此切片正文把围栏一并带出；不是切片器额外生成的“多余内容”。
3. 解析结果来自升级前的旧版公网 MinerU（`mode=precise`、`model=vlm`）；代码库在 12-22 已切换到私有化 MinerU 4.4.6（`6a330b0`），但 UAT 现场任务仍是旧解析链路产物，尚未验证新解析器输出。
4. 同类“多余内容”还包括第 1.3 节 JSON 请求体被拆散、字段顺序错乱（与 bug 1152751166001000131 同一份解析产物）。

### 定位结论

截图中的 ```txt / ```json 等代码围栏是切片正文中的合法 Markdown 格式标记（用于标识代码块或响应示例），不是解析产生的“多余内容”。GSI 页面当前按纯文本直接展示切片，因此把原始 Markdown 围栏符号显示出来了；AI 侧保留 Markdown 源格式用于检索与后续渲染是正确行为，无需在解析/切片阶段剥离围栏。建议 GSI 侧前端将切片内容按 Markdown 格式渲染，围栏会正常渲染为代码块而不是显示标记本身。

### 代码定位

- 解析链路与切片：`backend/app/core/clients/mineru.py`、`backend/app/core/rag/mineru.py`、`backend/app/core/rag/chunker.py`
- 切片正文原样保留 Markdown：`backend/app/core/rag/chunker.py`（代码块作为原子块保留）、`backend/app/modules/kb/parse_job/pipeline.py`（`content` 不做 HTML/围栏清洗）
- 解析产物落库：`backend/app/modules/kb/parse_job/runner.py`
- 前端展示侧：GSI 知识详情切片渲染（由 GSI 侧调整）

### 修复方向与状态

- 结论：非 AI 解析/切片缺陷，无需修改 AI 侧代码，按“无需处理”关闭。
- 处理建议：GSI 前端渲染切片内容时使用 Markdown 渲染（代码围栏应渲染为代码块）；AI 侧继续保留切片原始 Markdown，不做围栏剥离，避免破坏代码块内容与检索语义。
- 状态：已解决（GSI 侧吴强处理，TAPD 已流转至已解决）。

---

## 1152751166001000132

【知识平台- 知识管理-文档管理】选择上传文档录入知识，文档解析后，第一张解析图未解析出内容（AI问题）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000132 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-au |
| 创建时间 | 2026-12-15 08:58:09 |

### 现象与复现

上传「API文档.docx」（KB-0000087，测试-API接口）解析后，知识详情第 1 页第一条 Chunk 内容为空（界面显示只有序号「1.」），报告人预期第一屏应解析出「项目：AZ」「模块：Chat（智能对话）」等内容。

### 排查过程

核对解析产物：

1. 该文档解析任务与 133、131 为同一份 12-15 的旧 MinerU 产物；`parse_result.chunks` 第一项为 `seq=1, content=""`, `page_from=1, page_to=1, token_count=8`，第二项才包含 `# Postman 测试文档 — Chat 接口\n\n项目：AZ\n\n模块：Chat（智能对话）`。
2. 原因与 bug 1152751166001000137 相同：`<<<PAGE 1>>>` 页标记单独成片，旧版 `build_result_chunks` 未过滤剥离后为空的切片，空切片占用了第 1 条；实际上“项目：AZ / 模块：Chat”已在第 2 条切片中，只是被空切片挤到了后面。
3. 该问题已在代码库提交 `6defb4d` 修复（跳过空内容片并重编 seq）；UAT/SIT 现场数据未重跑。

### 定位结论

不是 MinerU 没有解析出“项目和模块”，而是页标记产生了空切片占第 1 条；内容仍在后续切片中。属于已知解析切片问题，代码已修复，需部署后对 KB-0000087 重新解析/重跑切片。

### 代码定位

- `backend/app/modules/kb/parse_job/pipeline.py` `build_result_chunks`
- `backend/app/modules/kb/parse_job/page_marks.py`
- `backend/tests/modules/kb/test_parse_job.py`
- 关联提交：`6defb4d`

### 修复方向与状态

- 代码修复：已完成（`6defb4d`），不需要新增代码。
- 部署与数据：部署后重新解析 KB-0000087「测试-API接口」或重跑切片步骤，确认第 1 条为「Postman 测试文档 — Chat 接口 / 项目：AZ / 模块：Chat（智能对话）」。
- 状态：已解决（TAPD 已流转至已解决，待重跑验证）。

---

## 1152751166001000131

【知识平台- 知识管理-文档管理】选择上传文档录入知识，文档解析后，解析内容缺失/错误（AI问题）

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000131 |
| 环境 | uat |
| 严重程度 / 优先级 | normal / medium |
| 状态 | resolved |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-au |
| 创建时间 | 2026-12-15 08:54:25 |

### 现象与复现

上传「API文档.docx」（KB-0000087，测试-API接口）解析后，切片内容与原文档不一致，报告人指出编码缺失/错误，且为共通问题希望全量修改。截图具体表现：

1. 第 1.1 节表格「鉴权」行原为 `Header : Authorization: Bearer <access_token>`，切片中变成 `Header : Authorization: Bearer`，`<access_token>` 丢失；
2. 第 1.3 节请求 Body JSON 原文为 `{"content": "11", "ui_language": "en", "attachment_ids": []}`，切片中字段被拆散、缺少外层花括号/引号，`ui_language` 变成 `ui\_language`，并混入 Markdown 转义；
3. 多处正文与表格接口字段出现缺失、顺序错乱或转义符残留。

### 排查过程

核对解析任务（与 133、132 同一份 KB-0000087 任务）与代码：

1. `parse_step.extract` 输出的原始正文已经缺少 `<access_token>`：表格单元为 `<td>Header : Authorization: Bearer</td>`；不是前端渲染把 `<access_token>` 当 HTML 标签隐藏，也不是切片后处理删除的（切片落库内容本身已缺失）。
2. 同一原始正文中第 1.3 节 JSON 已经被拆散为 `"content": "11"`、`"ui\_language": "en"`、`}`、`"attachment\\_ids": []` 等独立段落，顺序和结构在 MinerU 提取阶段就丢失；切片只是原样保留。
3. 该任务提交于 12-15，使用旧版公网 MinerU（`precise/vlm`），当时的 Word → LibreOffice PDF → MinerU 版面还原对代码/接口文档的 HTML 标签尖括号与 JSON 结构处理不保真；`u_language` 一类转义也来自 MinerU Markdown 输出。
4. 代码库在 12-22 已切换到私有化 MinerU 4.4.6（`6a330b0`）；当前现场数据仍是旧链路结果，尚未用新解析器重跑验证。
5. 可能的根因方向包括：Word 转 PDF 后再做版面/OCR 还原，尖括号文本被当作 HTML 标签解析、JSON 代码块被拆成普通段落、Markdown 转义破坏字段名。需要在重跑新解析器后确认是否仍复现，再决定修复层。

### 定位结论

解析内容缺失/错误发生在 MinerU 提取阶段，不是 AI 问答或切片逻辑导致；旧版公网 MinerU 对「接口文档」这类含 HTML/JSON 的 Word 文档还原保真度不足。当前代码已升级私有化 MinerU 4.4.6，但尚未在 UAT 重跑该文档验证；若新解析器仍复现，需要从解析前置/后处理或改用原生 docx 文本提取来保证代码文本保真。

### 代码定位

- 解析器与预处理：`backend/app/core/clients/mineru.py`、`backend/app/core/rag/mineru.py`、`backend/app/core/document/preprocess.py`（docx → PDF 转 LibreOffice）
- 切片与落库：`backend/app/core/rag/chunker.py`、`backend/app/modules/kb/parse_job/pipeline.py`、`runner.py`
- 升级提交：`6a330b0`
- 现场解析任务：KB-0000087「测试-API接口」，来源「API文档.docx」，12-15 的任务产物

### 修复方向与状态

建议方案（待确认）：

1. **先重跑验证**：部署私有化 MinerU 4.4.6 后重新解析「API文档.docx」，核对 `Bearer <access_token>`、1.3 节 JSON 原文与字段顺序是否恢复；如恢复则以重跑存量文档为主。
2. 若仍复现，建议：
   - 对含 `<...>` 文本做转义/保护，避免被当作 HTML 标签吞掉；对代码/JSON 段落保留原始换行与结构，不做 Markdown 转义（如 `ui\_language`）；
   - 评估对 Office 文档增加原文本结构提取路径（docx 直接读取 XML 文本/表格/代码）或提高解析档位/更换 OCR 模式，减少 Word → PDF → VLM 的多重失真；
   - 对解析结果增加质量校验（例如检测正文中的非法转义、明显缺失的尖括号内容、JSON 块结构损坏），必要时对任务标记警告或人工复核；
   - 与 133 同一文档一起做回归用例，避免只修围栏不修内容保真。

状态：已解决（TAPD 已流转至已解决，待报告人重跑新解析器验证）。

---

## 1152751166001000248

【知识平台- 知识管理-FAQ管理】文档解析上传文件后，解析会报错

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000248 |
| 环境 | uat |
| 严重程度 / 优先级 | 未填写 |
| 状态 | new |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-au |
| 创建时间 | 2026-12-23 14:33:21 |

### 现象与复现

在 FAQ 解析上传文档后任务失败。失败提示中带出了内部模型 / 配置信息（如 `deepseek`、模型行与 `max_tokens` 等），没有清晰告诉用户失败的是哪一段。吴强评论：

> AI来修改返回值，不要告诉用户太多，比如deepseek什么的，告诉失败的那一段位置

报告人另建议提供上传文件模板，并让解析失败提示更通俗。

### 排查过程

1. **配置根因（用户已修正）**：`parse-faq` 智能体此前引用的是默认模型行 `deepseek-v4-flash`（`max_tokens=4096`），不是 FAQ 专用行 `faq-extract`（`max_tokens=16384`）。长文档按段抽取 FAQ 时输出容易撞上 4096 上限而截断；用户已在环境与种子中把 `parse-faq` 改指向 `faq-extract`（对应提交 `1ba45e0`，场景种子一致性用例已覆盖）。
2. **错误话术根因**：
   - `faq_answer._truncated_error` 原先把 `parse-faq`、模型行键、`max_tokens`、`PARSE_FAQ_MAX_CHARS` 全拼进异常文案；模型调用失败还会通过 `model_failure` 带出上游异常原文（可能包含 `deepseek` 等模型名）。
   - `faq_extract._segment_failed` 直接把原异常文本拼在段号后面，最终由解析任务 `error_message` 原样通过 `#02` 返回给 GSI，内部配置与上游细节因此对用户可见。
3. **同类场景巡检**：7 个场景种子与引用模型行均存在且启用；除 `parse-faq` 外，`kb-answer`、`parse-suggest`、`kb-grade-judge`、`qc-rule-judge`、`qc-report-summary`、`dec-answer` 仍共用默认 `deepseek-v4-flash`。其中 `kb-answer` 的输出上限由 `KB_ANSWER_MAX_TOKENS=1500` 钉住、与行值无关；`parse-suggest` / `kb-grade-judge` / `dec-answer` 输出很短且有降级；`qc-rule-judge` 失败时已是固定对外文案；`qc-report-summary` 输出相对最长但失败会静默降级为确定性摘要。目前没有第二个场景像 `parse-faq` 一样「需要大输出上限却共用默认行」的硬故障；后续若质检报告规模明显变大，可再给 `qc-report-summary` 评估独立模型行。

### 定位结论

问题由两部分叠加：一是 `parse-faq` 之前绑定了默认模型行（小输出上限）导致长文档 FAQ 抽取失败，已在环境与种子修正；二是 FAQ 提取失败时对外文案暴露了模型 / 配置 / 上游异常细节，且失败位置不够突出。前者靠配置与种子对齐解决；后者在本轮改为只返回失败段号与页码位置，细节仅记服务端日志。

### 代码定位

- `backend/app/modules/kb/parse_job/faq_answer.py`：截断、超时、模型调用失败、空返回对外只给通用话术；模型行键与 `max_tokens` 等排障细节改记日志。
- `backend/app/modules/kb/parse_job/faq_extract.py`：`_segment_failed` 只返回「第 k/共 N 段失败（第 X-Y 页），请稍后重试或联系管理员」，不拼接原始异常文本；`_segment_page_label` 从页标记计算页码范围。
- `backend/app/modules/kb/parse_job/runner.py`：`_step_faq` 的场景 / 模板不可用也收敛为对外的通用提示，细节留在日志。
- 测试：`backend/tests/modules/kb/test_faq_extraction.py`、`backend/tests/modules/kb/test_parse_job.py`；文档：`docs/adr/0011-large-doc-faq-extraction.md`、`docs/refactor-roadmap.md`。

### 修复方向与状态

- 配置：`parse-faq` 指向 `faq-extract`（`max_tokens=16384`），环境与种子已对齐；存量环境需确认完成重载或重建配置表重放种子。
- 话术：已改为只带失败段位置与通用重试提示，不暴露模型名称、模型行键、`max_tokens`、环境变量名或上游异常原文。
- 状态：代码已修复（本地），待部署回归验证；TAPD 状态待流转。

### 关联巡检优化（2026-12-24）

按同一口径顺手收敛了其余对 GSI 的冗长异常信息（细节写服务端日志，对外给通用重试提示）：

1. `/v1` 基座 5xx：`_from_custom_exception` 统一归 `INTERNAL_ERROR` 500 + 通用文案；`#14` 生成失败台账收尾后返回「问答生成暂不可用，请稍后重试。」。
2. `#02` 解析：解析步 5xx 失败不再透出 MinerU 鉴权 / 档位 / 地址、LibreOffice 路径或文件系统路径；不支持的类型只报后缀；FAQ 分段告警去掉段大小与重叠配置细节；Office 回退告警只保留「转 PDF 失败」。
3. 知识发布与重复治理：越权切片与处置/分组/租户类错误改为数量或通用描述，不再拼内部 chunk_id / hit_id / 租户列表。
4. 语音质检：步骤失败对外统一使用该步兜底文案（不再拼接场景键、配置表名或未知异常类型），预选规则版本错误不再回显预选值。
5. 测试：`backend/tests/modules_api/base/test_contract_seams.py`、`backend/tests/modules_api/kb/test_chat_completion.py`、`backend/tests/modules/kb/test_parse_runner.py`、`backend/tests/modules/kb/test_parse_job.py`、`backend/tests/modules/voice/test_qc01_tracer.py`。

---

## 1152751166001000254

【业务平台-座席端-知识库】AI询问"医药相关小知识"，提示"服务内部处理失败"

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000254 |
| 环境 | sit |
| 严重程度 / 优先级 | normal / medium |
| 状态 | new |
| 报告人 | peifei.jia |
| 处理人 | 吴强;xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-24 10:03:51 |

### 现象与复现

test-zx 在座席端知识库发起 AI 提问「医药相关小知识」，界面提示「服务内部处理失败」。用户指定的会话 `9f408034-aa13-47fb-a8ed-0416b77568ae` 在 SIT 库中标题为「新对话」、消息数为 0。同一账号下其他有证据命中的提问（如「医药」「测试」之前的轮次）在近期也出现同类失败；纯粹无证据的提问（如「测试」）可以正常返回拒答。

### 排查过程

1. **SIT 数据核对**（数据来源：`119.3.181.134:39990/service_brain`）：该会话创建于 10:01:35，10:01:47 发起流式问答后失败，请求台账记为 `INTERNAL_ERROR`，未写入消息，因此会话停留在「新对话 / 0 条消息」。
2. **指标定位**：该轮问答命中 2 条证据（最高分 0.9985），检索耗时约 10–12 秒，生成阶段约 0.14–0.19 秒即失败，`tokens_in/out=0`，失败码 `MODEL_FAILED`；同一时段所有有证据进入生成的轮次均失败，无证据走拒答的轮次正常。说明检索正常，失败发生在模型生成调用。
3. **现场配置变化**：SIT 系统配置表在 12-23 17:03 重建后，所有有证据的问答开始持续失败（此前同日 14:00 左右仍正常）。12-24 10:09 模型连通性测试返回成功；10:13 有人在管理端更新模型配置密钥并执行智能体重载，但 10:13:51、10:14:38、10:15:10 的问答仍为 `MODEL_FAILED`。
4. **取到真实异常**：通过 SIT 管理端试问接口对同一会话复现，提示：
   `LLM 服务 调用失败：OpenAIAuthenticationError: Error code: 401 - {'code': 30014, 'message': 'Token is invalid.'}`。
5. **根因链**：配置表重建时模型行曾以占位密钥进入进程，启动期装配出的问答图持有了旧模型实例；之后管理端已把模型行密钥更新为有效值，且直接点「模型连通性测试」走数据库最新行可以通过，但「智能体重载」复用了已有的问答图，图里的旧模型实例没有重建，继续拿着旧密钥请求上游而收到 401。重载缓存指纹只包含模型名、模板、工具与中间件，没有包含 base_url / provider / 密钥 / 参数。

### 定位结论

- 检索与证据判定正常，故障点在生成阶段上游鉴权 `401 Token is invalid`。
- 数据库当前模型配置正确（同一行做连通性测试通过），问题是进程内问答图缓存了旧密钥模型实例；模型配置更新或管理端 reload 后，因装配指纹未变化而继续复用旧图。
- 对外只显示通用内部错误，未暴露真实原因；这也是界面只能看到「服务内部处理失败」的原因。

### 代码定位

- `backend/app/core/agents/assembly.py`：`_fingerprint` 只摘要了 `model_name` 等字段，未包含 `provider / base_url / api_key / params`；`_build_one` 命中旧指纹时直接复用已编译问答图，导致模型连接信息变更不生效。
- `backend/app/modules/system/agent_runtime/service.py`：`reload` 只对智能体装配打标重建，未联动刷新模型运行时快照，现场直接改库/换密钥后的一次 reload 无法保证拿到新连接。
- `backend/app/modules/system/model_config/service.py`：连通性测试每次按数据库行重新构造档案，因此会出现「页面测试通过、实际问答仍 401」的现象。

### 修复方向与状态

1. **现场恢复（优先）**：重启 SIT AI 服务进程，让问答图按当前数据库中的有效密钥重新装配；当前模型行连通性测试已通过。仅点管理端「智能体重载」无法修复旧图缓存。
2. **代码修复（已完成本地）**：
   - `assembly._fingerprint` 纳入模型档案的 `key / model / provider / base_url / 密钥摘要 / params`，模型连接信息变化即重建问答图；
   - `agent-runtime/reload` 同步调用 `invalidate_model_config_cache()`，重载时重新读取模型配置；
   - 回归测试：`backend/tests/core/test_agent_assembly.py`（模型名不变但换端点/密钥必须重建图）、`backend/tests/modules/system/test_agent_runtime_admin.py`（重载同时失效模型快照）。
3. 状态：代码已修复（本地），待部署回归验证；文档待同步 TAPD。

---

## 1152751166001000267

【业务平台-座席端-知识库】现阶段的AI问答需要调优，会时常出现没有权限，找不到内容等情况

### 基本信息

| 项目 | 内容 |
| --- | --- |
| TAPD 链接 | https://www.tapd.cn/tapd_fe/52751166/bug/detail/1152751166001000267 |
| 环境 | sit |
| 严重程度 / 优先级 | normal / medium |
| 状态 | new |
| 报告人 | peifei.jia |
| 处理人 | xingxu.meng |
| 测试账号 | test-zx |
| 创建时间 | 2026-12-24 16:26:36 |

### 现象与复现

账号 `test-zx` 在座席端知识库会话「2026年分析报告」中提问，第一次回答返回固定拒答「在您有权访问的知识库中没有找到足以回答这个问题的依据」，紧接着用同一问题再次提问又能正常回答报告内容。

### 排查过程

1. **指标核对**（SIT `sbp_ai_kb_chat_turn_metric`）：该会话 `a0d1d9ab-e187-4c81-a981-3929f226a961` 第一次提问命中 3 条证据、top_score=0.9755、tokens_in=1201、tokens_out=0、generate_ms=1771、no_evidence=false、finish_reason=stop、error_code=None，但落库回答是 53 字的 `NO_EVIDENCE_ANSWER` 且 citations 为空；同日 02:25「医药相关小知识」也出现 tokens_out=1024、无正文却返回拒答的轮次，2 分钟后同问题恢复正常。
2. **根因链**：`deepseek-v4-flash`（SiliconFlow）默认开启思考模式，隐藏 reasoning token 会占用输出预算；GSI 请求固定传 `options.max_output_tokens=1024`（覆盖模型行 8192），复杂提示词下思考耗尽预算、没有正文输出。流式消费 `_stream_answer` 跳过空正文分片，`turn.py` 又把空正文兜底成 `NO_EVIDENCE_ANSWER`，并错误标记 `no_evidence=false / finish_reason=stop`，对外表现为「有证据却无权限/找不到内容」的假拒答；非流式路径则会返回 502 空内容。
3. **实测验证**：关闭思考后 `extra_body={"thinking":{"type":"disabled"}}`，模型响应从约 4.8s / 93 output tokens 降到约 1.8s / 6 tokens，且不再出现只消耗隐藏 reasoning token 的情况。

### 定位结论

- 模型侧：DeepSeek V4 Flash 默认思考模式与 GSI 的 1024 输出上限叠加，导致生成阶段无正文。
- 代码侧：流式分支把模型空正文伪装成「无证据拒答」，且未按失败记录 `error_code`；非流式分支的空回答 502 口径与流式不一致。

### 代码定位

- `backend/app/modules/kb/chat/turn.py`：流式生成完成后先校验原始正文，空/纯空白按 `empty_answer()` 502 抛出，不再替换成 `NO_EVIDENCE_ANSWER`，由流式适配器记录 `MODEL_FAILED` 并发送错误帧。
- `backend/sql/sbp_ai_system_model_config.json`：`deepseek-v4-flash` 与 `faq-extract` 行 `default_config_json` 均增加 `extra_body={"thinking":{"type":"disabled"}}`。
- `backend/tests/modules/kb/test_chat_turn.py`、`backend/tests/modules/kb/test_chat_generation.py`、`backend/tests/modules/system/test_scene_registry.py`：覆盖空正文/空白正文模型失败、流式中断错误帧与 `error_code=MODEL_FAILED`、种子关闭思考的回归断言。

### 修复方向与状态

1. 代码已修复（本地）：流式空正文不再伪装拒答，改为模型失败并写入指标 `error_code=MODEL_FAILED`，不落库；非流式保持原 502 空内容口径。
2. 配置已处理：种子 `deepseek-v4-flash` 与 `faq-extract` 行均增加关闭思考参数；SIT 数据库同名两行已补 `extra_body`（保留原 `temperature/max_tokens/timeout/max_retries`）。
3. 验证：定向单测 61 passed，`check_docstrings.py` 与 `ruff check app tests` 通过；SIT 需部署新代码并重启/重载模型运行时，使已装配的问答图重新读取该参数后回归验证。
