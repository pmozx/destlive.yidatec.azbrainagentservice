# AI 预测平台与 AI 接口对接说明 · V3.0.1 第一轮修订（历史存档转写）

> **性质**：GSI 原件 `AI预测平台与AI接口对接说明.html`（第一轮修订）的**忠实转写**，仅作历史对照（该版已被第二轮修订（2026-12-16 收到，接口版本仍沿用 V3.0.1）取代；现行基线见 [`../README.md`](../README.md) 与 [`../00-接口契约版本变更概览v3.0.1.md`](../00-接口契约版本变更概览v3.0.1.md)）。
> **来源邮件**：[`../../99-邮件交流/03-ReAI 预测系统接口契约待确认事项清单第一轮及评审初步意见.md`](../../99-邮件交流/03-ReAI%20预测系统接口契约待确认事项清单第一轮及评审初步意见.md)（2026-12-15 09:49，附件原名 `AI预测V3.0.1-接口资料.zip`）。
> **原件**：[`AI预测平台与AI接口对接说明.html`](AI预测平台与AI接口对接说明.html)（809 行，102,566 字节，sha256 `b147d329d98a`…；页面徽标 `V3.0.1 · 2026-12-15 第一轮修订`；内嵌 OpenAPI `info.version = 3.0.1`）；同目录独立 JSON [`gsi-dec-ai-openapi.json`](gsi-dec-ai-openapi.json)（100,094 字节，sha256 `f1b4629ff35f`…，`info.description = 2026-12-15 第一轮契约修订。路径保持 v3。独立 JSON 为接口定义，HTML 内嵌同一份定义。`），与 HTML 内嵌定义为同一份内容。
> **口径**：只转写原件页面可见正文（含第一轮评审答复表、规则计算与枚举表、全部请求/响应样例与签名样例），不掺入第二轮修订及后续裁决；字段定义以同目录独立 OpenAPI 为准（字段表不在页面可见正文内）；第一轮 → 现行基线的变化见 [`../00-接口契约版本变更概览v3.0.1.md`](../00-接口契约版本变更概览v3.0.1.md)。

---

副标题：由 AI 判断员工旅程阶段并生成办理卡片

徽标：V3.0.1 · 2026-12-15 第一轮修订

## 1. 调用顺序与职责

GSI 管理旅程、阶段、任务、触发规则和员工办理事实。打开首页、提出问题或事实变化时，GSI 将配置版本和员工事实快照引用交给 AI。AI 查询配置和进度，判断员工各条旅程到达哪个阶段、有哪些任务可以办理，并返回阶段、推荐原因、员工话术和完整卡片列表。DEC-WEB 使用既有组件按返回顺序展示和翻页。

员工点击完成后，GSI 依据登录身份、任务归属、依赖和实际状态校验并幂等落库，生成新的事实快照，再请 AI 重新判断。推荐卡片本身不授予办理权限。事件驱动重新评估，Chat 统一展示一组翻页卡片。

### 1.1 阶段与卡片判定

按员工入职周期分别计算每个已分配旅程。先判断适用任务，再计算前置依赖与解锁条件。层内 AND/OR 依配置顺序折叠，强制前置全部满足，同类启用规则任一命中即可。设备条件必须命中同一设备。按配置顺序选择最早仍有适用必需任务未完成的阶段；无必需任务时按适用任务计算，空旅程保持未完成。不同旅程可以并行。当前阶段与可办理卡片分别返回，跨阶段提前开放的任务保留其真实 stage_id。缺少判断依据时返回原因，省略办理动作。

卡片按优先顺序返回 零张或多张。每张含节点与实例引用、所属阶段、标题、指引、推荐原因及建议操作。GSI 校验引用与当前授权，DEC-WEB 渲染卡片和按钮；AI 输出采用结构化数据及纯文本。并发响应以本次员工最新事实和配置版本为准，过期结果丢弃。

## 2. 首次打开 Chat 与再次进入

### 2.1 首次打开：GSI 根据 K 账号初始化旅程

1. 员工通过现有 SSO 登录 DEC-WEB。打开 Chat 时，GSI 从已认证会话取得 K 账号，统一为小写，关联系统用户和 CDP 员工档案，定位当前入职周期。登录过期时先重新登录；缺少有效档案、人工禁用或已离职时停止办理。
2. GSI 按业务部门和岗位匹配已启用模板，两项都须满足。显式“全部”覆盖对应维度，一级部门包含下级部门。可并行分配多个旅程。按“员工、入职周期、模板”唯一创建或复用每个实例，为任务提供稳定的办理引用。刷新、重试或同时打开多个标签页均复用同一实例。没有匹配项时，首页显示“当前暂无适用旅程”。
3. 实例保存后，GSI 调用 `POST /v3/dec/chat`，使用 `type=1`、`scene=HOME`，附请求编号、配置版本 `config_version` 和事实快照引用 `facts_ref`。K 账号用于 GSI 内部身份识别，AI 通过签名接口和本次快照引用读取员工进度。

### 2.2 AI 如何返回当前阶段和多张任务卡

AI 使用接口 03 按版本获取旅程、阶段顺序、节点指引、前置依赖和触发规则；已有相同版本配置时可复用缓存。使用接口 04 按本次 facts_ref 读取员工档案、旅程实例、任务完成事实和设备状态。以 template_id 找到模板，以 node_id 关联任务定义，以 task_ref 标识员工自己的任务。

AI 判断每条旅程的当前阶段和可办理任务，在首页请求的响应中按 journey_instance_id 返回 current_stage_ids 和判断原因，同时返回员工话术 answer 和按推荐顺序排列的 cards。每张卡含阶段、任务引用、标题、指引及建议动作。GSI 校验引用和办理权限，DEC-WEB 按返回顺序展示和翻页。

### 2.3 再次进入：GSI 读取已保存的进度

同一员工再次打开 Chat，GSI 按当前入职周期复用已有旅程和任务引用，读取已完成记录、设备状态及最新配置。新增匹配模板可补充分配，已有实例保留进度。再次进入仍使用 HOME，生成新的请求编号并引用最新事实。AI 按该快照重新判断当前阶段和下一步。员工点击完成时，由 GSI 校验并幂等保存，再通过接口 02 通知 AI 重新评估。正式返聘使用新的入职周期，历史周期保留。

### 2.4 同一员工的两次首页

| 时点 | GSI 的进度事实 | AI 的阶段判断和卡片 |
| --- | --- | --- |
| 09:00 首次打开 | 入职周期 cycle-demo，旅程 ji1，快照 00000000-0000-4000-8000-000000000017。账号可用，首日任务未完成。 | 入职首日 d1。展示「首次触达用户」和「Authenticator 配置」。密码重置等待 MFA 完成。 |
| 14:00 再次打开 | 复用旅程 ji1 和任务引用。新快照 00000000-0000-4000-8000-000000000018 中，Authenticator 任务 t2 已完成。 | 仍为入职首日 d1。依次展示「首次触达用户」和新解锁的「密码重置」。 |

接口 01 和接口 04 提供两个时点的完整 JSON。示例 UUID 用于离线对照，在线联调时使用本次签发值。

## 3. 第一轮评审答复

以本版独立 JSON 为接口基线，以下条款为双方实现目标。当前联调差异见版本与验收。

| 编号 | 主题 | GSI 答复 |
| --- | --- | --- |
| D-01 | 签名路径 | 采用实际请求路径 /v3/dec/chat。旧样例使用了 v2 路径，已修正。新版离线向量见签名章节，期望签名为 22af94f42000c0c01466a9e2644ea988cbbe23affdb3b0120981e2dd714bd91d。 |
| D-02 | 配置范围与缓存 | GSI 按当前入职周期已分配的旅程模板集合生成静态快照，包含仍在办理的停用模板、阶段、启用节点及其启用规则，规则目标仅保留范围内节点。config_version 为快照序列化字节的 SHA-256，按环境和版本缓存，同版本内容不可变。直接使用返回的版本值，勿对 JSONB 回读结果重新散列。04 按实例和任务引用关联，事实禁止跨请求缓存。 |
| D-03 | 两层条件折叠 | conditions[i].join 连接组内累计值与第 i 条条件，groups[i].join 连接外层累计值与第 i 组结果。两个数组各自首项的 join 忽略，建议填 AND。先组内再组间，均从左向右，无 AND 优先级。组和条件均不能为空。相同节点、相同动作的启用规则按 OR，强制父节点必须全部完成。每次固定一台设备计算整条规则，再对设备取 OR。无设备时以空设备计算一次，缺值条件即使 ne 或 out 也为假。 |
| D-04 | 接口数量 | 同意。共四个接口，均无 Query，两个 GET 仅使用路径参数。路径详见附件接口目录。 |
| D-05 | 交付基线 | 独立 gsi-dec-ai-openapi.json（OpenAPI 3.0.3，业务版本 3.0.1）为机读基线，HTML 下载内容与其一致。以相同样例名关联 01 请求与响应。shortcut 对应 503，设备场景见 02、03、04。 |
| D-06 | 请求正文 | tasks 仅出现在 04 事实数据中。01 签名采用完整 CHAT 请求，含 config_version、facts_ref，按原始 UTF-8 字节计算。 |
| D-07 | 错误处理 | 01/02 成功为裸对象，错误采用 HTTP 状态及 {request_id,error}，error 使用 OpenAPI 中的大写错误码。AI 对比请求与 04 的版本，冲突返回 409。03/04 先检查 HTTP，HTTP 200 下还须检查 code，只有 code=200 才读取 data，业务失败为 {code,msg}。网关非 2xx 不保证 JSON。 |
| D-08 | 快捷链接 | 本轮 type=2 返回 HTTP 503 和 SHORTCUT_UNAVAILABLE，禁止自动重试。shortcut_id 由 GSI 管理端生成并校验启用状态，AI 当作不透明字符串，无需下发字典。 |
| D-09 | 枚举与未知值 | 取值见附件字段表。field 为判断依据，source 可省略。未知动作、字段或运算符记录告警并停止该节点推荐，禁止默认放行。 |
| D-10 | 当前阶段与完成 | 按阶段 order 升序选择最早尚未完成的计分阶段，同序按数组顺序。每旅程 current_stage_ids 至多一个元素。以 04 的任务实例为准，有必需项只计必需项，否则计全部适用项。计分项非空且全部完成时 completed=true，阶段数组为空。空旅程为 false 和 []。 |
| D-11 | 幂等与重试 | 01 以 request_id 和原始正文摘要判重，同键同体回放，同键异体 409。02 以 event.id 判重，事件类型、主体、发生时间和周期共同标识原事件。已成功的决定只执行一次，重试回显本次请求引用，旧决定与新配置冲突时返回 409。410 和瞬时失败不缓存为成功。 01/02 连接 3 秒，请求 20 秒。01 普通超时由用户重试。02 通过持久队列退避重试，最多 8 次，首次失败后约 60 秒再试。建议 03/04 并行，每次最多 5 秒，仅网络或暂时性服务错误可在总预算内再试 2 次。 |
| D-12 | 卡片指引与附件 | 同意。description 承载节点 instructions 对应的指引。03 仅传 file_ref 和 name。DEC-WEB 经 GSI 按本人任务权限访问文件，AI 无需下载或回传附件。 |
| D-13 | 事实有效期 | 04 自签发起有效 15 分钟。收到业务码 410 后 AI 向 01/02 返回 HTTP 410。目标流程为 GSI 重新获取事实并换 request_id，最多立即重发一次，02 保留 event.id。每次 HTTP 请求重新签名。 |
| D-14 | 版本与数据集 | 统一为 V3.0.1，路径仍为 v3。契约示例使用 d1/w1，12 月 13 日浏览器验证使用包含入职前阶段的另一套模板。 |
| DC-01 | 地址与凭据 | UAT 地址、正向 gsi-service 和回查 ai-service 两个方向的密钥下发时间待双方环境负责人确认。沿用知识平台安全交换渠道，分别交付。 |
| DC-02 | 部署前缀 | 同意。回查分别以 /gsi-api/internal/ai/dec-configs 和 /gsi-api/internal/ai/dec-facts 为入口，后拼 /v3/{version} 或 /v3/{facts_ref}。签名使用含部署前缀的实际路径，网关须保留该路径。 |
| DC-03 | 防重放 | 同意。GSI 校验时间窗为前后 5 分钟，Redis 按调用方和 nonce 原子写入，TTL 10 分钟。重放返回业务码 401，存储不可用返回 503。 |
| DC-04 | 日期时间 | 预测接口的 occurred_at 和 as_of 使用 ISO 8601，发出时带 +08:00。纯日期为 YYYY-MM-DD，按 Asia/Shanghai 计算自然日。 |
| DC-05 | 超时与容量 | 01/02 连接 3 秒，请求 20 秒。01 普通超时由用户重试。02 通过持久队列退避重试，最多 8 次，首次失败后约 60 秒再试。建议 03/04 并行，每次最多 5 秒，仅网络或暂时性服务错误可在总预算内再试 2 次。 每次请求仅一名员工及其当前周期，旅程和卡片可多条。生产峰值、并发量和上限待双方压测确认，禁止静默截断。 |
| DC-06 | 联调与验收 | 同意六项基线。UAT 地址、含设备的测试员工、数据准备和联调窗口待双方环境负责人确认。请 AI 团队先按修订版反馈开发排期与可联调时间。 |

## 4. 规则计算与枚举

### 4.1 示例一 · 规则 mix

依次计算 G1 = ((上海 OR Sales) AND 入职天数 ≥ 2)，G2 = (在职 AND Engineer)，G3 = 账号有效。整条规则 = ((G1 OR G2) AND G3)。首日上海销售员工 G1 为假，G2 为假，G3 为真，最终为假。设备样例为入职第 4 天，三组为真、假、真，最终为真。若 G1、G2、G3 分别为真、假、假，整体仍为假。tools 仍要求 welcome 已完成。

### 4.2 示例二 · 规则 ipad

对同一条记录依次检查 iPad、已发放、发放满 3 天。12 月 13 日发放，12 月 16 日满足。若 iPad 仅发放 1 天，即使另一台电脑已发放 5 天也不满足。无设备时不给签收动作。完整条件见接口 03，设备样例见接口 04。

### 4.3 配置字段

| 来源或对象 | 字段及取值 |
| --- | --- |
| employee | region、position、status（在职）、accountStatus（有效）、department（in/out 比对 department_ids）、onboardDate。事实 account_status 和 employment_status 的 ACTIVE 分别映射为有效、在职。 |
| device | deviceType、deviceStatus（待发放 / 已发放 / 已签收）、sent、received、sentDays。对应 type、status、issued_on、received_on 及发放自然日差，发放当天为 0。 |
| time | today、days、due。入职当天为 1。due 的 ref 为节点 ID，非日期文字不参与日期比较。 |
| journey / stage / task | journey 和 progress 的 ref 为模板 ID，阶段和任务分别以 stage ID、node ID 为 ref。旅程 active / completed，进度 0–100 整数向下取整。阶段 upcoming / current / completed，任务 locked / pending / completed。未完成状态结合前置和解锁条件推导。 |
| op / join | eq、ne 表示等于、不等于。gt、ge、lt、le 为数值或日期比较。in、out 专用于部门。日期值 today 按 as_of 转北京时间。join 为 AND、OR。 |
| action | ASSIGN_TASK 分配、UNLOCK_TASK 解锁、COMPLETE_TASK 自动完成、ALLOW_MANUAL 允许手动确认。04 已分配任务限定推荐范围，AI 不创建实例。 |
| completion | EMPLOYEE_CONFIRM 员工确认、EXTERNAL_EVENT 系统确认、HYBRID 混合确认。系统确认不出手动动作，混合确认须命中 ALLOW_MANUAL。 |
| 卡片 | type=TASK。actions[].code 为 COMPLETE_TASK 或 CONFIRM_RECEIPT。无权限时返回 []。matched_rule_ids 填实际命中的规则 ID。 |
| 事件 | TASK_COMPLETED、DEVICE_CHANGED、EMPLOYEE_FACT_CHANGED、CONFIG_CHANGED、TIME_TICK。subject_ref 为可选变更对象引用。 |

## 5. 公共签名鉴权

采用知识接口 HMAC-SHA256 v1。正式地址使用 HTTPS。双方通过配置渠道分别交换调用地址与方向对应的密钥。POST 使用 UTF-8 JSON；GET 使用空正文。示例中的时间戳和密钥仅用于离线复算。

| 请求头 | 填写方式 |
| --- | --- |
| X-AI-Signature-Version | 固定 v1 |
| X-AI-Client-Id | GSI 请求填 gsi-service，AI 回查填 ai-service |
| X-AI-Timestamp | Unix 毫秒时间戳的十进制字符串，允许前后 5 分钟 |
| X-AI-Nonce | 每次发送重新生成，16 至 128 位字母、数字、下划线或连字符，推荐 UUID |
| X-AI-Signature | 使用该方向密钥计算的 64 位小写十六进制 HMAC-SHA256 |
| X-Request-Id | GSI 发起 POST 时与正文 request_id 一致，用于追踪 |
| Content-Type | POST 为 application/json，UTF-8 编码 |

### 5.1 签名原文，共七行

```text
v1
{client_id}
{timestamp}
{nonce}
{大写 HTTP 方法}
{实际请求路径}
{原始正文字节的 SHA-256 小写十六进制}
```

各行以 LF 连接，末尾无换行。路径保留部署前缀及原始编码，省略域名。本版四个接口均无查询参数。GET 的摘要按零字节计算。POST 先序列化，再签名并发送同一份字节。验签端检查调用身份、时间窗、签名及 nonce 重放。Mock 使用进程内 nonce 集合。正式 AI 服务多实例共用原子防重放存储，至少覆盖有效时间窗。每次重试重新生成时间戳、nonce 和签名。

### 5.2 可复算样例 · 原始正文

```json
{"request_id":"req-ask","config_version":"990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6","facts_ref":"00000000-0000-4000-8000-000000000017","type":1,"scene":"CHAT","message":"如何配置 Authenticator？"}
```

### 5.3 七行签名输入

```text
v1
gsi-service
1797033600000
example-dec-nonce-0001
POST
/v3/dec/chat
bd7a7ed6112c13aeccc5bbde2ba69288a186a48119f61d6848c5421f02dde2cb
```

### 5.4 测试密钥与期望签名

```text
示例密钥 example-only-dec-signing-key
X-AI-Signature: 22af94f42000c0c01466a9e2644ea988cbbe23affdb3b0120981e2dd714bd91d
```

独立 Mock 从 GSI_AI_API_KEY 读取正向密钥，从 DEC_AI_CALLBACK_SECRET 读取回查密钥，DEC_GSI_CONFIG_URL 指向含 /gsi-api/internal/ai/dec-configs 的配置入口。回查端使用 ai-service 身份和 GSI 已配置的回调验签密钥。

## 6. 接口 01 · 首页与问答（POST /v3/dec/chat）

GSI → AI · gsi-service

HOME 或 CHAT 使用 type=1，HOME 的 message 可为空字符串。CHAT 需提供非空 message，卡片追问可带 selected_task_ref。快捷链接使用 CHAT、type=2 和 shortcut_id，当前返回 503。按阶段 order 升序选择最早尚未完成的计分阶段，同序按数组顺序。每旅程 current_stage_ids 至多一个元素。以 04 的任务实例为准，有必需项只计必需项，否则计全部适用项。计分项非空且全部完成时 completed=true，阶段数组为空。空旅程为 false 和 []。01 以 request_id 和原始正文摘要判重，同键同体回放，同键异体 409。02 以 event.id 判重，事件类型、主体、发生时间和周期共同标识原事件。已成功的决定只执行一次，重试回显本次请求引用，旧决定与新配置冲突时返回 409。410 和瞬时失败不缓存为成功。

### 6.1 请求

**firstOpen · 首次打开 Chat**

```json
{
  "request_id": "req-home-1",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "type": 1,
  "scene": "HOME",
  "message": ""
}
```

**reopen · 完成 Authenticator 后再次进入**

```json
{
  "request_id": "req-home-2",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000018",
  "type": 1,
  "scene": "HOME",
  "message": ""
}
```

**ask · 普通 CHAT**

```json
{
  "request_id": "req-ask",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "type": 1,
  "scene": "CHAT",
  "message": "如何配置 Authenticator？"
}
```

**follow · 卡片追问**

```json
{
  "request_id": "req-follow",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "type": 1,
  "scene": "CHAT",
  "message": "这一步完成后做什么？",
  "selected_task_ref": "t2"
}
```

**shortcut · 快捷链接，预期 HTTP 503**

```json
{
  "request_id": "req-shortcut",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "type": 2,
  "scene": "CHAT",
  "message": "IT 服务入口",
  "shortcut_id": "s1"
}
```

### 6.2 HTTP 200

**firstOpen · 首次打开 Chat**

```json
{
  "request_id": "req-home-1",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "journeys": [
    {
      "journey_instance_id": "ji1",
      "current_stage_ids": [
        "d1"
      ],
      "completed": false,
      "reason": "首日必需任务尚未完成。"
    }
  ],
  "answer": "今天可以先阅读欢迎指引，然后配置 Authenticator。完成绑定后，就可以重置密码。",
  "cards": [
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "welcome",
      "task_ref": "t1",
      "title": "首次触达用户",
      "description": "阅读入职欢迎指引。",
      "reason": "入职首日可办理",
      "matched_rule_ids": [],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    },
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "mfa",
      "task_ref": "t2",
      "title": "Authenticator 配置",
      "description": "按指引绑定 K 账号。",
      "reason": "K 账号已可用",
      "matched_rule_ids": [
        "account"
      ],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    }
  ]
}
```

**reopen · 完成 Authenticator 后再次进入**

```json
{
  "request_id": "req-home-2",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000018",
  "journeys": [
    {
      "journey_instance_id": "ji1",
      "current_stage_ids": [
        "d1"
      ],
      "completed": false,
      "reason": "首日必需任务尚未完成。"
    }
  ],
  "answer": "Authenticator 已配置完成，可以重置密码。首日欢迎指引仍可办理。",
  "cards": [
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "welcome",
      "task_ref": "t1",
      "title": "首次触达用户",
      "description": "阅读入职欢迎指引。",
      "reason": "入职首日可办理",
      "matched_rule_ids": [],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    },
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "password",
      "task_ref": "t3",
      "title": "密码重置",
      "description": "完成 MFA 后重置密码。",
      "reason": "前置任务 Authenticator 配置已完成",
      "matched_rule_ids": [],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    }
  ]
}
```

**ask · 普通 CHAT**

```json
{
  "request_id": "req-ask",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "journeys": [
    {
      "journey_instance_id": "ji1",
      "current_stage_ids": [
        "d1"
      ],
      "completed": false,
      "reason": "首日必需任务尚未完成。"
    }
  ],
  "answer": "请按指引绑定 K 账号，附件可在任务详情查看。",
  "cards": [
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "mfa",
      "task_ref": "t2",
      "title": "Authenticator 配置",
      "description": "按指引绑定 K 账号。",
      "reason": "K 账号已可用",
      "matched_rule_ids": [
        "account"
      ],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    }
  ]
}
```

**follow · 卡片追问**

```json
{
  "request_id": "req-follow",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000017",
  "journeys": [
    {
      "journey_instance_id": "ji1",
      "current_stage_ids": [
        "d1"
      ],
      "completed": false,
      "reason": "首日必需任务尚未完成。"
    }
  ],
  "answer": "完成 Authenticator 配置后可重置密码。",
  "cards": [
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "d1",
      "node_id": "mfa",
      "task_ref": "t2",
      "title": "Authenticator 配置",
      "description": "按指引绑定 K 账号。",
      "reason": "K 账号已可用",
      "matched_rule_ids": [
        "account"
      ],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    }
  ]
}
```

### 6.3 HTTP 400

**INVALID_REQUEST · 请求字段或格式无效**

```json
{
  "request_id": "req-ask",
  "error": "INVALID_REQUEST"
}
```

### 6.4 HTTP 401

**INVALID_SIGNATURE · 签名无效、已超时或 nonce 重放**

```json
{
  "request_id": "req-ask",
  "error": "INVALID_SIGNATURE"
}
```

### 6.5 HTTP 404

**CONFIG_NOT_FOUND · 配置版本不存在**

```json
{
  "request_id": "req-ask",
  "error": "CONFIG_NOT_FOUND"
}
```

### 6.6 HTTP 409

**VERSION_MISMATCH · 配置版本与事实版本不一致**

```json
{
  "request_id": "req-ask",
  "error": "VERSION_MISMATCH"
}
```

**conflict · 幂等键冲突**

```json
{
  "request_id": "req-ask",
  "error": "IDEMPOTENCY_CONFLICT"
}
```

### 6.7 HTTP 410

**FACTS_EXPIRED · 事实快照已过期或不存在**

```json
{
  "request_id": "req-ask",
  "error": "FACTS_EXPIRED"
}
```

### 6.8 HTTP 503

**SERVICE_UNAVAILABLE · 依赖服务暂不可用**

```json
{
  "request_id": "req-ask",
  "error": "SERVICE_UNAVAILABLE"
}
```

**shortcut · 外部机器人尚未开通**

```json
{
  "request_id": "req-shortcut",
  "error": "SHORTCUT_UNAVAILABLE"
}
```

## 7. 接口 02 · 员工事实变更后重新判断（POST /v3/dec/events）

GSI → AI · gsi-service

事件变更后重新判断。时间带 +08:00，subject_ref 可选。无需展示时返回空字符串 answer 和空数组 cards，仍返回旅程判断。01 以 request_id 和原始正文摘要判重，同键同体回放，同键异体 409。02 以 event.id 判重，事件类型、主体、发生时间和周期共同标识原事件。已成功的决定只执行一次，重试回显本次请求引用，旧决定与新配置冲突时返回 409。410 和瞬时失败不缓存为成功。

### 7.1 请求

**完整样例**

```json
{
  "request_id": "req-ev-1",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000019",
  "event": {
    "id": "ev-1",
    "type": "DEVICE_CHANGED",
    "subject_ref": "d-ipad",
    "occurred_at": "2026-12-16T09:00:00+08:00"
  }
}
```

### 7.2 HTTP 200

**完整样例**

```json
{
  "request_id": "req-ev-1",
  "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
  "facts_ref": "00000000-0000-4000-8000-000000000019",
  "journeys": [
    {
      "journey_instance_id": "ji1",
      "current_stage_ids": [
        "w1"
      ],
      "completed": false,
      "reason": "首日必需任务已完成，常用工具介绍待办理。"
    }
  ],
  "answer": "已进入第一周。可查看常用工具介绍，收到 iPad 后请确认签收。",
  "cards": [
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "w1",
      "node_id": "tools",
      "task_ref": "t4",
      "title": "常用 IT 工具介绍",
      "description": "查看服务台和常用工具说明。",
      "reason": "已满足办理条件",
      "matched_rule_ids": [
        "mix"
      ],
      "actions": [
        {
          "code": "COMPLETE_TASK",
          "label": "确认完成"
        }
      ]
    },
    {
      "type": "TASK",
      "journey_instance_id": "ji1",
      "stage_id": "w1",
      "node_id": "receipt",
      "task_ref": "t5",
      "title": "iPad 签收",
      "description": "核对资产编号，收到 iPad 后确认签收。",
      "reason": "已满足办理条件",
      "matched_rule_ids": [
        "ipad"
      ],
      "actions": [
        {
          "code": "CONFIRM_RECEIPT",
          "label": "确认签收"
        }
      ]
    }
  ],
  "event_id": "ev-1"
}
```

### 7.3 HTTP 400

**INVALID_REQUEST · 请求字段或格式无效**

```json
{
  "request_id": "req-ev-1",
  "error": "INVALID_REQUEST"
}
```

### 7.4 HTTP 401

**INVALID_SIGNATURE · 签名无效、已超时或 nonce 重放**

```json
{
  "request_id": "req-ev-1",
  "error": "INVALID_SIGNATURE"
}
```

### 7.5 HTTP 404

**CONFIG_NOT_FOUND · 配置版本不存在**

```json
{
  "request_id": "req-ev-1",
  "error": "CONFIG_NOT_FOUND"
}
```

### 7.6 HTTP 409

**VERSION_MISMATCH · 配置版本与事实版本不一致**

```json
{
  "request_id": "req-ev-1",
  "error": "VERSION_MISMATCH"
}
```

**conflict · 幂等键冲突**

```json
{
  "request_id": "req-ev-1",
  "error": "IDEMPOTENCY_CONFLICT"
}
```

### 7.7 HTTP 410

**FACTS_EXPIRED · 事实快照已过期或不存在**

```json
{
  "request_id": "req-ev-1",
  "error": "FACTS_EXPIRED"
}
```

### 7.8 HTTP 503

**SERVICE_UNAVAILABLE · 依赖服务暂不可用**

```json
{
  "request_id": "req-ev-1",
  "error": "SERVICE_UNAVAILABLE"
}
```

## 8. 接口 03 · AI 查询旅程、任务和规则配置（GET /gsi-api/internal/ai/dec-configs/v3/{version}）

AI → GSI · ai-service

GSI 按当前入职周期已分配的旅程模板集合生成静态快照，包含仍在办理的停用模板、阶段、启用节点及其启用规则，规则目标仅保留范围内节点。config_version 为快照序列化字节的 SHA-256，按环境和版本缓存，同版本内容不可变。直接使用返回的版本值，勿对 JSONB 回读结果重新散列。04 按实例和任务引用关联，事实禁止跨请求缓存。conditions[i].join 连接组内累计值与第 i 条条件，groups[i].join 连接外层累计值与第 i 组结果。两个数组各自首项的 join 忽略，建议填 AND。先组内再组间，均从左向右，无 AND 优先级。组和条件均不能为空。相同节点、相同动作的启用规则按 OR，强制父节点必须全部完成。每次固定一台设备计算整条规则，再对设备取 OR。无设备时以空设备计算一次，缺值条件即使 ne 或 out 也为假。

### 8.1 请求

```text
GET /gsi-api/internal/ai/dec-configs/v3/990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6
```

无查询参数，正文为空。

### 8.2 HTTP 200

**config · 配置快照**

```json
{
  "code": 200,
  "data": {
    "timezone": "Asia/Shanghai",
    "journeys": [
      {
        "id": "it",
        "name": "新员工 IT 准备",
        "department_scope": [
          "*"
        ],
        "position_scope": [
          "*"
        ],
        "stages": [
          {
            "id": "d1",
            "name": "入职首日",
            "order": 1
          },
          {
            "id": "w1",
            "name": "第一周",
            "order": 2
          }
        ]
      }
    ],
    "nodes": [
      {
        "id": "welcome",
        "journey_id": "it",
        "stage_id": "d1",
        "title": "首次触达用户",
        "required": true,
        "completion": "EMPLOYEE_CONFIRM",
        "parent_ids": [],
        "instructions": "阅读入职欢迎指引。",
        "attachments": [],
        "order": 1,
        "due": ""
      },
      {
        "id": "mfa",
        "journey_id": "it",
        "stage_id": "d1",
        "title": "Authenticator 配置",
        "required": true,
        "completion": "EMPLOYEE_CONFIRM",
        "parent_ids": [],
        "instructions": "按指引绑定 K 账号。",
        "attachments": [
          {
            "file_ref": "file-demo-1",
            "name": "Authenticator 配置指引.pdf"
          }
        ],
        "order": 2,
        "due": ""
      },
      {
        "id": "password",
        "journey_id": "it",
        "stage_id": "d1",
        "title": "密码重置",
        "required": true,
        "completion": "EMPLOYEE_CONFIRM",
        "parent_ids": [
          "mfa"
        ],
        "instructions": "完成 MFA 后重置密码。",
        "attachments": [],
        "order": 3,
        "due": ""
      },
      {
        "id": "tools",
        "journey_id": "it",
        "stage_id": "w1",
        "title": "常用 IT 工具介绍",
        "required": true,
        "completion": "EMPLOYEE_CONFIRM",
        "parent_ids": [
          "welcome"
        ],
        "instructions": "查看服务台和常用工具说明。",
        "attachments": [],
        "order": 4,
        "due": ""
      },
      {
        "id": "receipt",
        "journey_id": "it",
        "stage_id": "w1",
        "title": "iPad 签收",
        "required": false,
        "completion": "HYBRID",
        "parent_ids": [
          "welcome"
        ],
        "instructions": "核对资产编号，收到 iPad 后确认签收。",
        "attachments": [],
        "order": 5,
        "due": ""
      }
    ],
    "rules": [
      {
        "id": "account",
        "version": 1,
        "action": "UNLOCK_TASK",
        "target_node_ids": [
          "mfa"
        ],
        "groups": [
          {
            "join": "AND",
            "conditions": [
              {
                "join": "AND",
                "source": "employee",
                "field": "accountStatus",
                "op": "eq",
                "value": "有效"
              }
            ]
          }
        ]
      },
      {
        "id": "mix",
        "version": 1,
        "action": "UNLOCK_TASK",
        "target_node_ids": [
          "tools"
        ],
        "groups": [
          {
            "join": "AND",
            "conditions": [
              {
                "join": "AND",
                "field": "region",
                "op": "eq",
                "value": "上海"
              },
              {
                "join": "OR",
                "field": "position",
                "op": "eq",
                "value": "Sales"
              },
              {
                "join": "AND",
                "field": "days",
                "op": "ge",
                "value": 2
              }
            ]
          },
          {
            "join": "OR",
            "conditions": [
              {
                "join": "AND",
                "field": "status",
                "op": "eq",
                "value": "在职"
              },
              {
                "join": "AND",
                "field": "position",
                "op": "eq",
                "value": "Engineer"
              }
            ]
          },
          {
            "join": "AND",
            "conditions": [
              {
                "join": "AND",
                "field": "accountStatus",
                "op": "eq",
                "value": "有效"
              }
            ]
          }
        ]
      },
      {
        "id": "ipad",
        "version": 1,
        "action": "ALLOW_MANUAL",
        "target_node_ids": [
          "receipt"
        ],
        "groups": [
          {
            "join": "AND",
            "conditions": [
              {
                "join": "AND",
                "field": "deviceType",
                "op": "eq",
                "value": "iPad"
              },
              {
                "join": "AND",
                "field": "deviceStatus",
                "op": "eq",
                "value": "已发放"
              },
              {
                "join": "AND",
                "field": "sentDays",
                "op": "ge",
                "value": 3
              }
            ]
          }
        ]
      }
    ]
  }
}
```

**business400 · 业务错误 400**

```json
{
  "code": 400,
  "msg": "请求字段或格式无效"
}
```

**business401 · 业务错误 401**

```json
{
  "code": 401,
  "msg": "签名无效、已超时或 nonce 重放"
}
```

**business404 · 业务错误 404**

```json
{
  "code": 404,
  "msg": "配置版本不存在"
}
```

**business503 · 业务错误 503**

```json
{
  "code": 503,
  "msg": "依赖服务暂不可用"
}
```

## 9. 接口 04 · AI 查询员工进度事实（GET /gsi-api/internal/ai/dec-facts/v3/{facts_ref}）

AI → GSI · ai-service

04 自签发起有效 15 分钟。收到业务码 410 后 AI 向 01/02 返回 HTTP 410。目标流程为 GSI 重新获取事实并换 request_id，最多立即重发一次，02 保留 event.id。每次 HTTP 请求重新签名。 04 仅按路径签发引用查询。两条 GET 均先检查 HTTP，再检查业务 code。

### 9.1 请求

```text
GET /gsi-api/internal/ai/dec-facts/v3/00000000-0000-4000-8000-000000000017
```

无查询参数，正文为空。

reopen 和 device 请求分别将最后一段替换为 00000000-0000-4000-8000-000000000018 和 00000000-0000-4000-8000-000000000019。

### 9.2 HTTP 200

**firstOpen · 首次打开 Chat**

```json
{
  "code": 200,
  "data": {
    "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
    "facts_ref": "00000000-0000-4000-8000-000000000017",
    "cycle_ref": "cycle-demo",
    "as_of": "2026-12-13T09:00:00+08:00",
    "employee": {
      "department_path": [
        "销售部",
        "华东区"
      ],
      "position": "Sales",
      "region": "上海",
      "entry_date": "2026-12-13",
      "employment_status": "ACTIVE",
      "account_status": "ACTIVE",
      "department_ids": [
        "sales",
        "east"
      ]
    },
    "journeys": [
      {
        "instance_id": "ji1",
        "template_id": "it"
      }
    ],
    "tasks": [
      {
        "task_ref": "t1",
        "journey_instance_id": "ji1",
        "node_id": "welcome",
        "completed": false
      },
      {
        "task_ref": "t2",
        "journey_instance_id": "ji1",
        "node_id": "mfa",
        "completed": false
      },
      {
        "task_ref": "t3",
        "journey_instance_id": "ji1",
        "node_id": "password",
        "completed": false
      },
      {
        "task_ref": "t4",
        "journey_instance_id": "ji1",
        "node_id": "tools",
        "completed": false
      },
      {
        "task_ref": "t5",
        "node_id": "receipt",
        "journey_instance_id": "ji1",
        "completed": false
      }
    ],
    "devices": []
  }
}
```

**reopen · 完成 Authenticator 后再次进入**

```json
{
  "code": 200,
  "data": {
    "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
    "facts_ref": "00000000-0000-4000-8000-000000000018",
    "cycle_ref": "cycle-demo",
    "as_of": "2026-12-13T14:00:00+08:00",
    "employee": {
      "department_path": [
        "销售部",
        "华东区"
      ],
      "position": "Sales",
      "region": "上海",
      "entry_date": "2026-12-13",
      "employment_status": "ACTIVE",
      "account_status": "ACTIVE",
      "department_ids": [
        "sales",
        "east"
      ]
    },
    "journeys": [
      {
        "instance_id": "ji1",
        "template_id": "it"
      }
    ],
    "tasks": [
      {
        "task_ref": "t1",
        "journey_instance_id": "ji1",
        "node_id": "welcome",
        "completed": false
      },
      {
        "task_ref": "t2",
        "journey_instance_id": "ji1",
        "node_id": "mfa",
        "completed": true
      },
      {
        "task_ref": "t3",
        "journey_instance_id": "ji1",
        "node_id": "password",
        "completed": false
      },
      {
        "task_ref": "t4",
        "journey_instance_id": "ji1",
        "node_id": "tools",
        "completed": false
      },
      {
        "task_ref": "t5",
        "node_id": "receipt",
        "journey_instance_id": "ji1",
        "completed": false
      }
    ],
    "devices": []
  }
}
```

**device · 首日完成，iPad 发放满三天**

```json
{
  "code": 200,
  "data": {
    "config_version": "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",
    "facts_ref": "00000000-0000-4000-8000-000000000019",
    "cycle_ref": "cycle-demo",
    "as_of": "2026-12-16T09:00:00+08:00",
    "employee": {
      "department_path": [
        "销售部",
        "华东区"
      ],
      "position": "Sales",
      "region": "上海",
      "entry_date": "2026-12-13",
      "employment_status": "ACTIVE",
      "account_status": "ACTIVE",
      "department_ids": [
        "sales",
        "east"
      ]
    },
    "journeys": [
      {
        "instance_id": "ji1",
        "template_id": "it"
      }
    ],
    "tasks": [
      {
        "task_ref": "t1",
        "journey_instance_id": "ji1",
        "node_id": "welcome",
        "completed": true
      },
      {
        "task_ref": "t2",
        "journey_instance_id": "ji1",
        "node_id": "mfa",
        "completed": true
      },
      {
        "task_ref": "t3",
        "journey_instance_id": "ji1",
        "node_id": "password",
        "completed": true
      },
      {
        "task_ref": "t4",
        "journey_instance_id": "ji1",
        "node_id": "tools",
        "completed": false
      },
      {
        "task_ref": "t5",
        "node_id": "receipt",
        "journey_instance_id": "ji1",
        "completed": false
      }
    ],
    "devices": [
      {
        "device_ref": "d-ipad",
        "type": "iPad",
        "status": "已发放",
        "issued_on": "2026-12-13",
        "received_on": ""
      },
      {
        "device_ref": "d-pc",
        "type": "电脑",
        "status": "已签收",
        "issued_on": "2026-12-12",
        "received_on": "2026-12-13"
      }
    ]
  }
}
```

**business400 · 业务错误 400**

```json
{
  "code": 400,
  "msg": "请求字段或格式无效"
}
```

**business401 · 业务错误 401**

```json
{
  "code": 401,
  "msg": "签名无效、已超时或 nonce 重放"
}
```

**business410 · 业务错误 410**

```json
{
  "code": 410,
  "msg": "事实快照已过期或不存在"
}
```

**business503 · 业务错误 503**

```json
{
  "code": 503,
  "msg": "依赖服务暂不可用"
}
```

## 10. 版本状态与联调验收

以下为另一套包含「入职前」阶段的演示模板记录。2026-12-13 已使用新建联调员工在 DEC-WEB 完成两次独立浏览器会话。首次打开，AI Mock 通过签名查询配置和员工事实，返回「入职前」及 4 张任务卡。完成「办公设备申请」后再次登录，同一旅程进入「入职首日」，显示 3 张卡和已完成记录。随后完成 Authenticator 配置，首页返回「密码重置」，任务完成事件经 /v3/dec/events 投递成功，员工端读取到同一张后续任务卡。这些结果已在 119 联调库验证。正式 AI 服务仍待双方联调。

2026-12-15 在本机 GSI、DEC-WEB、独立 AI Mock 与联调库完成六项验收。浏览器验证首次双卡、完成绑定后出现密码重置、重新登录保留进度和重复事件仅展示一次。接口验证第一周切换、设备缺失提示与补录、并行旅程和跨员工拒绝。另验证签名防重放、同键冲突、失效引用的 410 传导和 GSI 换引用重发。正式 AI 服务与 UAT 验收待双方安排。

验收用例：首次登录同时返回欢迎指引和 Authenticator 卡片；完成绑定后返回密码重置卡片；首日必需任务完成后进入第一周；设备数据缺失时返回等待原因；重复事件只展示一次；并行旅程和不同员工的数据分别隔离。
