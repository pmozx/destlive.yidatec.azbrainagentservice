# 座席辅助 CTI 智能匹配与 AI 接口对接说明 · v2.1（历史存档转写）

> **性质**：GSI 原件 `座席辅助CTI智能匹配与AI接口对接说明-v2.1.html` 的**忠实转写**，仅作历史对照（该版本已被 v2.2 取代；现行基线见 [`../README.md`](../README.md) 与 [`../00-接口契约版本变更概览v2.2.md`](../00-接口契约版本变更概览v2.2.md)）。
> **来源邮件**：[`../../99-邮件交流/01-座席辅助CTI智能匹配与AI接口对接说明.md`](../../99-邮件交流/01-座席辅助CTI智能匹配与AI接口对接说明.md)（2026-12-14 16:24，附件原名 `座席辅助CTI智能匹配与AI接口对接说明.html`）。
> **原件**：[`座席辅助CTI智能匹配与AI接口对接说明-v2.1.html`](座席辅助CTI智能匹配与AI接口对接说明-v2.1.html)（112 行，31,469 字节，页面徽标 `v2.1`；内嵌 OpenAPI 3.0.3 `info.version = 2.1`，该版未随信下发独立 JSON 文件）。
> **口径**：只转写原件内容，不掺入后续版本的裁决与修订；v2.1→v2.2 的全部变化见 [`../00-接口契约版本变更概览v2.2.md`](../00-接口契约版本变更概览v2.2.md)。

---

## 1. 服务职责与接入约定

副标题：座席输入问题描述，AI 查询 GSI 开单目录并推荐分类，座席确认后回填工单。

徽标：`v2.1` · `2 个接口` · `JSON · UTF-8` · `HMAC-SHA256 · v1`

| 接口 | 调用方 | 提供方 | 方法及路径 |
| --- | --- | --- | --- |
| 01 CTI 智能匹配 | GSI | AI | `POST /v1/tickets/cti/match` |
| 02 获取 CTI 目录 | AI | GSI | `GET /gsi-api/internal/ai/cti-catalog` |

双方分别提供服务根地址，拼接表中完整路径。生产环境使用 HTTPS。请求与响应均使用 UTF-8。接口 01 的唯一业务输入为问题描述，接口 02 提供完整候选目录。

## 2. 调用流程

1. **提交问题**：GSI 生成请求编号，调用接口 01。
2. **获取目录**：AI 使用独立签名调用接口 02，获取可选分类。
3. **返回推荐**：AI 评分并按降序返回最多三条结果。
4. **确认回填**：GSI 核对编号，座席选择后回填工单。

## 3. 公共请求头与签名

沿用知识平台 HMAC v1 签名规则。每个方向使用各自的共享密钥，通过安全渠道交付。密钥仅用于本地计算，禁止随请求发送。以下五个请求头均为必填项。

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 |
| --- | --- | --- | --- |
| X-AI-Signature-Version | string | 必填 | 固定为 v1 |
| X-AI-Client-Id | string | 必填 | 接口 01 为 gsi-service，接口 02 为 ai-service |
| X-AI-Timestamp | string | 必填 | 13 位 Unix 毫秒时间戳，允许时差为正负 5 分钟。 |
| X-AI-Nonce | string | 必填 | 每次请求生成新的 UUID。验签端允许 16 至 128 位英文字母、数字、短横线和下划线，拒绝有效期内重放。 |
| X-AI-Signature | string | 必填 | HMAC-SHA256 结果，64 位小写十六进制字符串。 |

按以下顺序用换行符 LF 拼接七行，最后一行末尾不加换行。花括号部分替换为实际值。对拼接串的 UTF-8 字节使用共享密钥计算签名。

```text
v1
{X-AI-Client-Id}
{X-AI-Timestamp}
{X-AI-Nonce}
{大写 HTTP 方法}
{完整请求路径}
{原始请求体的 SHA-256 小写十六进制摘要}
```

路径包含实际前缀，省略协议、主机和端口。接口 02 的签名路径包含 /gsi-api，空正文的 SHA-256 摘要如下。

```text
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

> 注意：先将 JSON 编码为 UTF-8 字节，再对同一份字节计算摘要并发送。空格、换行和转义方式都会影响摘要。查询目录时重新生成时间戳、随机值与签名。

## 4. 接口 01 · CTI 智能匹配

`POST /v1/tickets/cti/match`

GSI → AI　·　Content-Type: application/json; charset=utf-8　·　X-AI-Client-Id: gsi-service

### 4.1 请求正文

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 必填 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `problem` | string | 必填 | 座席输入的自然语言问题，去除首尾空白后须有内容 | `"VPN 连接失败"` |

请求示例：

```json
{
  "request_id": "65126e5d-edbe-4963-8034-be9808b69c53",
  "problem": "VPN 连接失败"
}
```

### 4.2 成功响应 · HTTP 200

AI 自行确定匹配算法和推荐阈值。直接返回以下对象。

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 必填 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `matches` | object[] | 必填 | 按分数降序排列，编号不可重复，最多三项，未命中返回空数组 | — |
| `matches[].info_id` | string | 必填 | 开单信息编号，保留前导零，必须来自接口 02 的当前目录 | `"101"` |
| `matches[].percent` | integer | 必填 | 匹配分数，整数 0 至 100 | `99` |

匹配成功示例：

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

无匹配示例（同一示例目录下询问“打印机卡纸”）：

```json
{
  "request_id": "9b9bc55b-5645-4147-8903-1b7c1a34c5aa",
  "matches": []
}
```

### 4.3 失败响应 · HTTP 400 / 401 / 503

| 字段路径 | 类型 | 是否必需 | 中文说明／约束 | 示例值 |
| --- | --- | --- | --- | --- |
| `request_id` | string | 可选 | GSI 生成的请求编号，成功时原样返回 | `"65126e5d-edbe-4963-8034-be9808b69c53"` |
| `error` | object | 必填 | 错误详情 | — |
| `error.code` | string | 必填 | 错误码 | `"CATALOG_UNAVAILABLE"` |
| `error.message` | string | 必填 | 原因 | `"Unable to read CTI catalog"` |
| `error.retryable` | boolean | 必填 | 是否可以重试 | `true` |

HTTP 503 · 无可用目录示例：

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

> v2.1 原件只给出 503 这一份失败响应示例，400 / 401 的完整示例至 v2.2 才补入。

## 5. 接口 02 · 获取 CTI 目录

`GET /gsi-api/internal/ai/cti-catalog`

AI → GSI　·　X-AI-Client-Id: ai-service

### 5.1 请求参数

无查询参数，无请求正文。签名时使用零字节正文的摘要。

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

完整目录示例：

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

若 AI 缓存目录，完整拉取成功后再更新并移除失效编号。读取失败且无可用目录时，接口 01 返回 HTTP 503。

签名校验失败（请同时检查 HTTP 状态和业务码）：

```json
{
  "code": 401,
  "msg": "AI 回调签名无效"
}
```

## 6. 座席页面字段对应

接口 01 仅返回关联编号和匹配分数。GSI 根据 info_id 查询当前开单信息，生成推荐卡片并在座席确认后回填。

| 字段 | 来源 | 页面用途 | 示例 |
| --- | --- | --- | --- |
| info_id | 01 / 02 | 关联推荐结果与目录条目 | 101 |
| percent | 01 | 匹配度 | 99% |
| description | 02 | 推荐描述，缺失时使用应用名称 | VPN 连接失败 |
| app_name | 02 | Catalog Name | VPN |
| category | 02 | BS 业务大类 | Network |
| sub_category | 02 | Service | VPN |
| configuration_item | 02 | Assignment Group | Support |
| cti | 02 | 与问题摘要组合生成 Short Description | Network/VPN |

## 7. 错误码说明

### 7.1 接口 01

AI 返回相应 HTTP 状态码。已解析出请求编号时回显 request_id。错误对象包含 code、message 及布尔值 retryable。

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

| HTTP | 错误码 | 处理 |
| --- | --- | --- |
| 400 | INVALID_REQUEST | 检查请求编号与问题描述，请求仅含 request_id 和 problem。 |
| 401 | UNAUTHORIZED | 检查签名、时间戳与随机值。 |
| 503 | CATALOG_UNAVAILABLE | 检查目录地址、服务凭证、连通性及响应完整性。恢复后重试。 |

### 7.2 接口 02

HTTP 异常或业务码 code 非 200 均视为读取失败。业务码 401 表示签名校验失败、请求过期或随机值重复，503 表示鉴权配置或鉴权服务不可用。失败响应使用 code 和 msg。

```json
{"code":401,"msg":"AI 回调签名无效"}
```

## 8. 联调验收

| 场景 | 核对结果 |
| --- | --- |
| 拉取目录 | AI 主动发起 GET 请求，双向签名各自验证，检查条目数与编号唯一性。 |
| 匹配 VPN 问题 | 使用示例目录，AI 返回编号 101。GSI 按编号找到对应开单信息，座席选择后回填。 |
| 多条结果 | 最多三项，分数为 0 至 100 的整数，按降序返回，无重复编号。 |
| 无匹配 | 目录正常可用，问题与条目无关时返回 HTTP 200 和空数组。 |
| 反向调用失败 | 目录鉴权失败且无可用目录时，匹配接口返回 HTTP 503。 |
| 目录条目已移除 | GSI 拒绝含失效编号的推荐并提示重新匹配，AI 重新获取目录。 |

## 9. 签名核对样例

以下使用固定演示密钥 cti-example-only，仅供离线核算。实际调用时使用各方向的密钥及新时间戳、随机值。每段签名原文均按 UTF-8 编码，末尾无换行。

### 9.1 接口 01

实际签名正文：

```text
{"request_id":"65126e5d-edbe-4963-8034-be9808b69c53","problem":"VPN 连接失败"}
```

签名原文：

```text
v1
gsi-service
1797206400000
6f1bbcb9-3c96-4ab0-bdeb-102adab89d01
POST
/v1/tickets/cti/match
79660b1cb82231b1f950f9fd07dbe54df566e01d91278e261d14a21428ca2766
```

预期签名：

```text
c9d806b212ff746430ffd4bbbe38812cdcdf18982984c52502f0a97ab2239b92
```

### 9.2 接口 02

正文长度为零。

签名原文：

```text
v1
ai-service
1797206400000
6f1bbcb9-3c96-4ab0-bdeb-102adab89d02
GET
/gsi-api/internal/ai/cti-catalog
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

预期签名：

```text
f983897f1df7df937e48da22d76c0362c59edb4d8546e931e4748acfca682dd8
```
