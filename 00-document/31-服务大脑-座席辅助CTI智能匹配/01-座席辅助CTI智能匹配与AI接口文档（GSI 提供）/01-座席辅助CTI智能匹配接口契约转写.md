# 01-座席辅助CTI智能匹配接口契约转写

> 本文是 GSI《座席辅助 CTI 智能匹配接口对接说明》v2.1 的**忠实转写**：字段、约束、样例、错误码、验收用例一律按原件保留，不加本方实现注解。
> 原件：`座席辅助CTI智能匹配与AI接口对接说明.html`（112 行；页面徽标 `v2.1` · `2 个接口` · `JSON · UTF-8` · `HMAC-SHA256 · v1`）。
> 原件中语义空缺或两处不一致之处，正文只嵌一句「见问题清单 T-xx」作指针，不在此裁决；一切分析写在 [`../02-座席辅助CTI智能匹配业务说明与需求分析/`](../02-座席辅助CTI智能匹配业务说明与需求分析/README.md)。
> 我方离线复算：两个方向的签名样例均可复现（§3.5），**未出现 21 子域那类「样例路径与端点版本不一致」的缺陷**。

---

## §1 契约概览

### 1.1 两个接口与调用方向（原文）

| 接口 | 调用方 | 提供方 | 方法及路径 |
| --- | --- | --- | --- |
| 01 CTI 智能匹配 | GSI | AI | `POST /v1/tickets/cti/match` |
| 02 获取 CTI 目录 | AI | GSI | `GET /gsi-api/internal/ai/cti-catalog` |

### 1.2 服务职责与接入约定（原文）

> 座席输入问题描述，AI 查询 GSI 开单目录并推荐分类，座席确认后回填工单。

> 双方分别提供服务根地址，拼接表中完整路径。生产环境使用 HTTPS。请求与响应均使用 UTF-8。接口 01 的唯一业务输入为问题描述，接口 02 提供完整候选目录。

### 1.3 页面标识

- 标题：`座席辅助 CTI 智能匹配接口对接说明`
- 徽标：`v2.1` · `2 个接口` · `JSON · UTF-8` · `HMAC-SHA256 · v1`
- 页脚：`GSI × AI　·　座席辅助 CTI 智能匹配　·　v2.1`
- 侧栏章节（页面导航顺序）：服务职责与接入约定 / 调用流程 / 公共签名鉴权 / 01 CTI 智能匹配 / 02 获取 CTI 目录 / 座席页面字段对应 / 错误码说明 / 联调验收 / 签名核对样例。
- 页面提供「下载 OpenAPI 3.0 JSON」按钮，导出内嵌的 OpenAPI 3.0.3 定义（`info.version = 2.1`，与徽标一致）；其权威性见问题清单 T-14。

---

## §2 调用流程（原文）

| 步 | 标题 | 原文 |
| --- | --- | --- |
| 1 | 提交问题 | GSI 生成请求编号，调用接口 01。 |
| 2 | 获取目录 | AI 使用独立签名调用接口 02，获取可选分类。 |
| 3 | 返回推荐 | AI 评分并按降序返回最多三条结果。 |
| 4 | 确认回填 | GSI 核对编号，座席选择后回填工单。 |

---

## §3 公共请求头与签名

### 3.1 请求头（原文「公共请求头与签名」）

> 沿用知识平台 HMAC v1 签名规则。每个方向使用各自的共享密钥，通过安全渠道交付。密钥仅用于本地计算，禁止随请求发送。以下五个请求头均为必填项。

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 |
| --- | --- | --- | --- |
| `X-AI-Signature-Version` | string | 必填 | 固定为 `v1` |
| `X-AI-Client-Id` | string | 必填 | 接口 01 为 `gsi-service`，接口 02 为 `ai-service` |
| `X-AI-Timestamp` | string | 必填 | 13 位 Unix 毫秒时间戳，允许时差为正负 5 分钟。 |
| `X-AI-Nonce` | string | 必填 | 每次请求生成新的 UUID。验签端允许 16 至 128 位英文字母、数字、短横线和下划线，拒绝有效期内重放。 |
| `X-AI-Signature` | string | 必填 | HMAC-SHA256 结果，64 位小写十六进制字符串。 |

### 3.2 签名原文，共七行（原文）

> 按以下顺序用换行符 LF 拼接七行，最后一行末尾不加换行。花括号部分替换为实际值。对拼接串的 UTF-8 字节使用共享密钥计算签名。

```
v1
{X-AI-Client-Id}
{X-AI-Timestamp}
{X-AI-Nonce}
{大写 HTTP 方法}
{完整请求路径}
{原始请求体的 SHA-256 小写十六进制摘要}
```

- 第 6 行「完整请求路径」：> 路径包含实际前缀，省略协议、主机和端口。接口 02 的签名路径包含 `/gsi-api`。

### 3.3 正文摘要（原文）

> 先将 JSON 编码为 UTF-8 字节，再对同一份字节计算摘要并发送。空格、换行和转义方式都会影响摘要。查询目录时重新生成时间戳、随机值与签名。

接口 02 无正文，其空字节串的 SHA-256 摘要（原文给出）：

```
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

### 3.4 签名核对样例（原文「签名核对样例」）

> 以下使用固定演示密钥 `cti-example-only`，仅供离线核算。实际调用时使用各方向的密钥及新时间戳、随机值。每段签名原文均按 UTF-8 编码，末尾无换行。

**接口 01 · 实际签名正文**

```json
{"request_id":"65126e5d-edbe-4963-8034-be9808b69c53","problem":"VPN 连接失败"}
```

**接口 01 · 签名原文**

```
v1
gsi-service
1797206400000
6f1bbcb9-3c96-4ab0-bdeb-102adab89d01
POST
/v1/tickets/cti/match
79660b1cb82231b1f950f9fd07dbe54df566e01d91278e261d14a21428ca2766
```

**接口 01 · 预期签名**

```
c9d806b212ff746430ffd4bbbe38812cdcdf18982984c52502f0a97ab2239b92
```

**接口 02 · 正文长度为零，签名原文**

```
v1
ai-service
1797206400000
6f1bbcb9-3c96-4ab0-bdeb-102adab89d02
GET
/gsi-api/internal/ai/cti-catalog
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

**接口 02 · 预期签名**

```
f983897f1df7df937e48da22d76c0362c59edb4d8546e931e4748acfca682dd8
```

### 3.5 我方离线复算结论

| 项 | 原件给出 | 我方复算 | 结论 |
| --- | --- | --- | --- |
| 01 正文 SHA-256 | `79660b1c…ca2766` | 同（紧凑 JSON、UTF-8） | 一致 |
| 01 期望签名 | `c9d806b2…2239b92` | 同（密钥 `cti-example-only`，路径 `/v1/tickets/cti/match`） | 一致 |
| 02 空正文 SHA-256 | `e3b0c442…52b855` | 同（空字节串标准值） | 一致 |
| 02 期望签名 | `f983897f…682dd8` | 同（client_id `ai-service`，路径含 `/gsi-api`） | 一致 |

取证脚本：`.scratch/cti-intake/verify_sign_sample.py`（工作区脚本，不入文档目录）。**样例的路径口径与端点口径一致**，不存在需要裁决的版本冲突；签名相关的残余只在密钥归属与出站地址（见问题清单 TC-01 / TC-02）。

---

## §4 01 CTI 智能匹配

`GSI → AI`　·　`Content-Type: application/json; charset=utf-8`　·　`X-AI-Client-Id: gsi-service`

### 4.1 请求正文

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 必填 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `problem` | string | 必填 | 座席输入的自然语言问题，去除首尾空白后须有内容 | `"VPN 连接失败"` |

```json
{
  "request_id": "65126e5d-edbe-4963-8034-be9808b69c53",
  "problem": "VPN 连接失败"
}
```

两处字段的契约空缺：`request_id` 的重试语义见问题清单 T-03；`problem` 的长度上限与校验严格度见 T-07，中英混排的处理口径见 T-13。

### 4.2 成功响应 · HTTP 200

> AI 自行确定匹配算法和推荐阈值。直接返回以下对象。

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 必填 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `matches` | object[] | 必填 | 按分数降序排列，编号不可重复，最多三项，未命中返回空数组 | — |
| `matches[].info_id` | string | 必填 | 开单信息编号，保留前导零，必须来自接口 02 的当前目录 | `"101"` |
| `matches[].percent` | integer | 必填 | 匹配分数，整数 0 至 100 | `99` |

匹配成功：

> `matches[].info_id` 的「当前目录」时点见问题清单 T-01，前导零处理见 T-11；`matches[].percent` 的语义、最低阈值与并列排序见 T-06。

```json
{
  "request_id": "65126e5d-edbe-4963-8034-be9808b69c53",
  "matches": [
    {
      "info_id": "101",
      "percent": 99
    }
  ]
}
```

无匹配（原文标注：同一示例目录下询问「打印机卡纸」）：

```json
{
  "request_id": "9b9bc55b-5645-4147-8903-1b7c1a34c5aa",
  "matches": []
}
```

### 4.3 失败响应 · HTTP 400 / 401 / 503

> AI 返回相应 HTTP 状态码。已解析出请求编号时回显 request_id。错误对象包含 code、message 及布尔值 retryable。

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 可选 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `error` | object | 必填 | 错误详情 | — |
| `error.code` | string | 必填 | 错误码 | `"CATALOG_UNAVAILABLE"` |
| `error.message` | string | 必填 | 原因 | `"Unable to read CTI catalog"` |
| `error.retryable` | boolean | 必填 | 是否可以重试 | `true` |

```json
{
  "request_id": "65126e5d-edbe-4963-8034-be9808b69c53",
  "error": {
    "code": "CATALOG_UNAVAILABLE",
    "message": "Unable to read CTI catalog",
    "retryable": true
  }
}
```

400 与 401 无原文样例（见问题清单 T-08）。

---

## §5 02 获取 CTI 目录

`AI → GSI`　·　`X-AI-Client-Id: ai-service`

### 5.1 请求

> 无查询参数，无请求正文。签名时使用零字节正文的摘要。

### 5.2 成功响应 · HTTP 200 且 code = 200

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `code` | integer | 必填 | 成功时为 200 | `200` |
| `msg` | string | 必填 | 结果说明 | `"success"` |
| `data` | object | 必填 | 目录数据 | — |
| `data.total` | integer | 必填 | 等于 items 长度 | `2` |
| `data.items` | object[] | 必填 | 完整可用目录，编号唯一 | — |
| `data.items[].info_id` | string | 必填 | 开单信息编号，保留前导零 | `"101"` |
| `data.items[].app_name` | string | 必填 | 应用名称，允许空字符串 | `"VPN"` |
| `data.items[].description` | string | 必填 | 业务描述，允许空字符串 | `"VPN 连接失败"` |
| `data.items[].cti` | string | 必填 | 开单分类名称或路径 | `"Network/VPN"` |
| `data.items[].category` | string | 必填 | 业务大类，允许空字符串 | `"Network"` |
| `data.items[].sub_category` | string | 必填 | 服务子类，允许空字符串 | `"VPN"` |
| `data.items[].configuration_item` | string | 必填 | 配置项，允许空字符串 | `"Support"` |

```json
{
  "code": 200,
  "msg": "success",
  "data": {
    "total": 2,
    "items": [
      {
        "info_id": "101",
        "app_name": "VPN",
        "description": "VPN 连接失败",
        "cti": "Network/VPN",
        "category": "Network",
        "sub_category": "VPN",
        "configuration_item": "Support"
      },
      {
        "info_id": "102",
        "app_name": "Outlook",
        "description": "邮件无法发送",
        "cti": "Email/Outlook",
        "category": "Email",
        "sub_category": "Outlook",
        "configuration_item": "Mail"
      }
    ]
  }
}
```

### 5.3 失败响应

> HTTP 异常或业务码 code 非 200 均视为读取失败。业务码 401 表示签名校验失败、请求过期或随机值重复，503 表示鉴权配置或鉴权服务不可用。失败响应使用 code 和 msg。

```json
{
  "code": 401,
  "msg": "AI 回调签名无效"
}
```

失败时的 HTTP 状态码原文未声明（见问题清单 T-09）。

### 5.4 缓存与失效（原文三处，合并照录）

1. §5.2 之后：> 若 AI 缓存目录，完整拉取成功后再更新并移除失效编号。读取失败且无可用目录时，接口 01 返回 HTTP 503。
2. §4.2 出参 `matches[].info_id`：> 必须来自接口 02 的当前目录。
3. §8 验收「目录条目已移除」：> GSI 拒绝含失效编号的推荐并提示重新匹配，AI 重新获取目录。

三处合起来未定义刷新频率、可接受的陈旧窗口与「当前」的时点，见问题清单 T-01。

---

`data.items[]` 里 `cti` 与 `category` / `sub_category` 的关系见问题清单 T-05；哪些字段参与匹配与空值语义见 T-02；条数量级与拉取成本见 T-12。

## §6 座席页面字段对应（原文）

> 接口 01 仅返回关联编号和匹配分数。GSI 根据 info_id 查询当前开单信息，生成推荐卡片并在座席确认后回填。

| 字段 | 来源 | 页面用途 | 示例 |
| --- | --- | --- | --- |
| `info_id` | 01 / 02 | 关联推荐结果与目录条目 | `101` |
| `percent` | 01 | 匹配度 | `99%` |
| `description` | 02 | 推荐描述，缺失时使用应用名称 | `VPN 连接失败` |
| `app_name` | 02 | Catalog Name | `VPN` |
| `category` | 02 | BS 业务大类 | `Network` |
| `sub_category` | 02 | Service | `VPN` |
| `configuration_item` | 02 | Assignment Group | `Support` |
| `cti` | 02 | 与问题摘要组合生成 Short Description | `Network/VPN` |

---

## §7 错误码说明（原文）

### 7.1 接口 01

> AI 返回相应 HTTP 状态码。已解析出请求编号时回显 request_id。错误对象包含 code、message 及布尔值 retryable。

| HTTP | 错误码 | 处理 |
| --- | --- | --- |
| 400 | `INVALID_REQUEST` | 检查请求编号与问题描述，请求仅含 request_id 和 problem。 |
| 401 | `UNAUTHORIZED` | 检查签名、时间戳与随机值。 |
| 503 | `CATALOG_UNAVAILABLE` | 检查目录地址、服务凭证、连通性及响应完整性。恢复后重试。 |

### 7.2 接口 02

> HTTP 异常或业务码 code 非 200 均视为读取失败。业务码 401 表示签名校验失败、请求过期或随机值重复，503 表示鉴权配置或鉴权服务不可用。失败响应使用 code 和 msg。

---

## §8 联调验收（原文）

| 场景 | 核对结果 |
| --- | --- |
| 拉取目录 | AI 主动发起 GET 请求，双向签名各自验证，检查条目数与编号唯一性。 |
| 匹配 VPN 问题 | 使用示例目录，AI 返回编号 101。GSI 按编号找到对应开单信息，座席选择后回填。 |
| 多条结果 | 最多三项，分数为 0 至 100 的整数，按降序返回，无重复编号。 |
| 无匹配 | 目录正常可用，问题与条目无关时返回 HTTP 200 和空数组。 |
| 反向调用失败 | 目录鉴权失败且无可用目录时，匹配接口返回 HTTP 503。 |
| 目录条目已移除 | GSI 拒绝含失效编号的推荐并提示重新匹配，AI 重新获取目录。 |

---

## §9 版本与材料状态

### 9.1 版本标记

| 位置 | 写法 |
| --- | --- |
| 页面标题与页脚 | `v2.1` |
| 页面徽标 | `v2.1` |
| 内嵌 OpenAPI `info.version` | `2.1` |
| 内嵌 OpenAPI `openapi` | `3.0.3` |

三处版本写法一致，无 21 子域那种「徽标 V3 / 机读 3.0.0-design」的差异。v2.1 是否为迭代版、上一版有何变更，本轮材料未说明（见 T-14）。

### 9.2 说明页与内嵌 OpenAPI 的表述差异（机读定义更严格处）

| 项 | 说明页 | 内嵌 OpenAPI |
| --- | --- | --- |
| 01 请求体多余字段 | 400 处理行写「请求仅含 request_id 和 problem」 | `additionalProperties: false` 显式禁止额外字段 |
| `problem` 约束 | 去除首尾空白后须有内容 | `pattern: "\\S"`；**无 `maxLength`** |
| `request_id` 形态 | 「GSI 生成的请求编号」 | `format: "uuid"` |
| `matches` 约束 | 最多三项、编号不可重复、降序 | `maxItems: 3`；去重与降序为文档约束，schema 无法表达 |
| 目录字段可空范围 | `app_name` / `description` / `category` / `sub_category` / `configuration_item` 允许空字符串 | 上述均为 `type: string`、无 `minLength`；`info_id` 与 `cti` 有 `minLength: 1` |
| 02 响应形状 | 「成功响应 · HTTP 200 且 code = 200」 | `oneOf`（成功体 / `{code, msg}` 失败体），另声明 `default`「目录读取失败」 |
| 02 失败 HTTP 状态 | 未写 | `default` 未声明状态码（见 T-09） |
| 01 失败响应 `request_id` | 「可选」 | 未列入 `required`（与说明页一致） |

### 9.3 材料清单状态

本轮随邮件只下发一份 HTML，**无独立 OpenAPI `.json`、无独立 JSON 样例文件、无 400/401 失败样例、无历史版本**。据此只能做单份转写，不做版本差异比对。相关条目：T-08（样例缺失）、T-14（真源与版本）。
