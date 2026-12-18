# AI 预测平台与 AI 接口对接说明 · v1（历史存档转写）

> **性质**：GSI 原件 `AI预测平台与AI接口对接说明.html` 的**忠实转写**，仅作历史对照（该版已被 V3.0.1 第一轮修订（2026-12-15）与第二轮修订（2026-12-16）取代；现行基线见 [`../README.md`](../README.md) 与 [`../00-接口契约版本变更概览v3.0.1.md`](../00-接口契约版本变更概览v3.0.1.md)）。
> **来源邮件**：[`../../99-邮件交流/01-【服务大脑】AI 预测系统接口设计文档同步及开发计划确认.md`](../../99-邮件交流/01-【服务大脑】AI%20预测系统接口设计文档同步及开发计划确认.md)（2026-12-14 08:44，附件原名 `AI预测平台与AI接口对接说明.html`）。
> **原件**：[`AI预测平台与AI接口对接说明.html`](AI预测平台与AI接口对接说明.html)（423 行，56,467 字节，sha256 `ed7702939dfb`…；页面徽标 `V3 · AI Mock 首页闭环已验证`；内嵌 OpenAPI 3.0.3 `info.version = 3.0.0-design`，该版未随信下发独立 JSON 文件）。
> **口径**：只转写原件页面可见正文（含全部请求/响应样例与签名样例），不掺入后续版本的裁决与修订；字段定义以内嵌 OpenAPI 为准（不在页面可见正文内）；v1 → V3.0.1 的全部变化见 [`../00-接口契约版本变更概览v3.0.1.md`](../00-接口契约版本变更概览v3.0.1.md)。

---

副标题：由 AI 判断员工旅程阶段并生成办理卡片

徽标：V3 · AI Mock 首页闭环已验证

## 1. 调用顺序与职责

GSI 管理旅程、阶段、任务、触发规则和员工办理事实。打开首页、提出问题或事实变化时，GSI 将配置版本和员工事实快照引用交给 AI。AI 查询配置和进度，判断员工各条旅程到达哪个阶段、有哪些任务可以办理，并返回阶段、推荐原因、员工话术和完整卡片列表。DEC-WEB 使用既有组件按返回顺序展示和翻页。

员工点击完成后，GSI 依据登录身份、任务归属、依赖和实际状态校验并幂等落库，生成新的事实快照，再请 AI 重新判断。推荐卡片本身不授予办理权限。事件的结果直接进入员工 Chat。

### 1.1 阶段与卡片判定

按员工入职周期分别计算每个已分配旅程。先判断适用任务，再计算前置依赖与解锁条件。层内 AND/OR 依配置顺序折叠，强制前置全部满足，同类启用规则任一命中即可。设备条件必须命中同一设备。按配置顺序选择最早仍有适用必需任务未完成的阶段；无必需任务时按适用任务计算，空旅程保持未完成。不同旅程可以并行。当前阶段与可办理卡片分别返回，跨阶段提前开放的任务保留其真实 stage_id。缺少判断依据时返回原因，省略办理动作。

卡片按优先顺序返回 0 至多张。每张含节点与实例引用、所属阶段、标题、指引、推荐原因及建议操作。GSI 校验引用与当前授权，DEC-WEB 渲染卡片和按钮；AI 输出采用结构化数据及纯文本。并发响应以本次员工最新事实和配置版本为准，过期结果丢弃。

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
| 09:00 首次打开 | 入职周期 cycle-demo，旅程 ji1，快照 fx-017。账号可用，首日任务未完成。 | 入职首日 d1。展示「首次触达用户」和「Authenticator 配置」。密码重置等待 MFA 完成。 |
| 14:00 再次打开 | 复用旅程 ji1 和任务引用。新快照 fx-018 中，Authenticator 任务 t2 已完成。 | 仍为入职首日 d1。优先展示新解锁的「密码重置」，然后展示尚未完成的「首次触达用户」。 |

接口 01 和接口 04 提供两个时点的完整 JSON。示例中的短引用用于对照字段。

## 3. 公共签名鉴权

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

### 3.1 签名原文，共七行

```text
v1
{client_id}
{timestamp}
{nonce}
{大写 HTTP 方法}
{实际请求路径}
{原始正文字节的 SHA-256 小写十六进制}
```

各行以 LF 连接，末尾无换行。路径保留部署前缀及原始编码，省略域名。本版三个接口均无查询参数。GET 的摘要按零字节计算。POST 先序列化，再签名并发送同一份字节。验签端检查调用身份、时间窗、签名及 nonce 重放。Mock 使用进程内 nonce 集合。正式 AI 服务多实例共用原子防重放存储，至少覆盖有效时间窗。每次重试重新生成时间戳、nonce 和签名。

### 3.2 可复算样例 · 原始正文

```json
{"request_id":"req-001","scene":"CHAT","type":2,"shortcut_id":"s1","message":"IT服务入口","tasks":[]}
```

### 3.3 七行签名输入

```text
v1
gsi-service
1797033600000
example-dec-nonce-0001
POST
/v2/dec/chat
58c7be280cbc9940083ac0b6ea9c0493562c8a693c7657cbc04d8fb8db1f2383
```

### 3.4 测试密钥与期望签名

```text
示例密钥 example-only-dec-signing-key
X-AI-Signature: d6929c63179bcd133de3d42f40aff3617bf02347a26559108a0a68cc5bc23303
```

独立 Mock 从 GSI_AI_API_KEY 读取正向密钥，从 DEC_AI_CALLBACK_SECRET 读取回查密钥，DEC_GSI_CONFIG_URL 指向含 /gsi-api/internal/ai/dec-configs 的配置入口。回查端使用 ai-service 身份和 GSI 已配置的回调验签密钥。

## 4. 接口 01 · 首页与问答（POST /v3/dec/chat）

提供方 AI，调用身份 gsi-service

打开首页或员工提问时调用。scene 为 HOME 或 CHAT。type=1 用于首页、输入问题和点击任务卡；卡片追问可附 selected_task_ref。type=2 用于快捷链接，附 shortcut_id，外部机器人本轮预留；未接入时明确返回不可用。

### 4.1 请求

**请求示例**

```json
{
  "request_id": "req-home-1",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-017",
  "type": 1,
  "scene": "HOME",
  "message": ""
}
```

### 4.2 响应

**HTTP 200**

```json
{
  "request_id": "req-home-1",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-017",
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

**再次打开 Chat · 请求**

```json
{
  "request_id": "req-home-2",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-018",
  "type": 1,
  "scene": "HOME",
  "message": ""
}
```

**再次打开 Chat · 当前阶段与任务卡片**

```json
{
  "request_id": "req-home-2",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-018",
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
    },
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
    }
  ]
}
```

## 5. 接口 02 · 员工事实变更后重新判断（POST /v3/dec/events）

提供方 AI，调用身份 gsi-service

任务完成、设备状态变更、员工资料变更、配置生效、时间到达时触发。event.type 取 TASK_COMPLETED、DEVICE_CHANGED、EMPLOYEE_FACT_CHANGED、CONFIG_CHANGED 或 TIME_TICK。已知变更对象时附 event.subject_ref。GSI 传事实引用，AI 判断是否进入新阶段、是否应在 Chat 出卡。同一 event.id 重试返回同一结果。无需展示时允许 answer 为空、cards 为空。

### 5.1 请求

**请求示例**

```json
{
  "request_id": "req-ev-1",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-017",
  "event": {
    "id": "ev-1",
    "type": "EMPLOYEE_FACT_CHANGED",
    "occurred_at": "2026-12-13T09:00:00+08:00"
  }
}
```

### 5.2 响应

**HTTP 200**

```json
{
  "request_id": "req-ev-1",
  "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
  "facts_ref": "fx-017",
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
  ],
  "event_id": "ev-1"
}
```

## 6. 接口 03 · AI 查询旅程、任务和规则配置（GET /gsi-api/internal/ai/dec-configs/v3/{version}）

提供方 GSI，调用身份 ai-service

version 取请求中的 config_version。返回该版本下本次旅程范围的完整配置，覆盖阶段顺序、节点、前置依赖、说明、附件元数据、规则和绑定关系。AI 按版本缓存。

### 6.1 请求

```text
GET /gsi-api/internal/ai/dec-configs/v3/68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b
```

无 Query 参数，请求正文为空。

### 6.2 响应

**HTTP 200**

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
        "attachments": []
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
        "attachments": []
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
        "attachments": []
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
        "attachments": []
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
                "field": "account_status",
                "op": "eq",
                "value": "ACTIVE"
              }
            ]
          }
        ]
      }
    ]
  }
}
```

## 7. 接口 04 · AI 查询员工进度事实（GET /gsi-api/internal/ai/dec-facts/v3/{facts_ref}）

提供方 GSI，调用身份 ai-service

facts_ref 是 GSI 为本次请求签发的不可猜测快照引用。限已签名 AI 服务读取，绑定员工入职周期、配置版本与有效期。返回同一时点的任务完成记录、设备、员工属性和时间。任务引用可供 AI 推荐；实际办理时由 GSI 校验。过期返回 410，由 GSI 重新取快照并使用新请求编号。

### 7.1 请求

```text
GET /gsi-api/internal/ai/dec-facts/v3/fx-017
```

无 Query 参数，请求正文为空。

### 7.2 响应

**HTTP 200**

```json
{
  "code": 200,
  "data": {
    "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
    "facts_ref": "fx-017",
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
      "account_status": "ACTIVE"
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
      }
    ],
    "devices": []
  }
}
```

**再次打开 Chat · 同一入职周期的最新事实**

```json
{
  "code": 200,
  "data": {
    "config_version": "68277cbccbc47323b43fd5408ba39a9eeecc76b3bf787ebdcc0926a9df964c1b",
    "facts_ref": "fx-018",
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
      "account_status": "ACTIVE"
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
      }
    ],
    "devices": []
  }
}
```

## 8. 版本状态与联调验收

2026-12-13 已使用新建联调员工在 DEC-WEB 完成两次独立浏览器会话。首次打开，AI Mock 通过签名查询配置和员工事实，返回「入职前」及 4 张任务卡。完成「办公设备申请」后再次登录，同一旅程进入「入职首日」，显示 3 张卡和已完成记录。随后完成 Authenticator 配置，首页返回「密码重置」，任务完成事件经 /v3/dec/events 投递成功，员工端读取到同一张后续任务卡。这些结果已在 119 联调库验证。正式 AI 服务仍待双方联调。

验收用例：首次登录同时返回欢迎指引和 Authenticator 卡片；完成绑定后返回密码重置卡片；首日必需任务完成后进入第一周；设备数据缺失时返回等待原因；重复事件只展示一次；并行旅程和不同员工的数据分别隔离。
