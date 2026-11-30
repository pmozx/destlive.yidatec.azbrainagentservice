# 04 · content_hash 计算规则对齐确认单（待 GSI 确认）

> 版本 v1.2 · 编入 2026-11-30 · **状态：待 GSI 确认**
> 本版变更：**页码（`page_from` / `page_to`）不再参与摘要**，参与字段收敛为 `seq` / `heading` / `content`；第四节全部黄金样本已按新口径重算。本侧代码在切换日同步改为三字段（见 C11）。
> 涉及接口：`03.1 POST /v1/knowledge/entries`、`03.3 POST /v1/knowledge/entries/{publication_id}`（两者同一规则）
> 契约依据：`01-知识平台与AI接口对接说明-v3.md` §六.03.1 / §六.03.3 字段 `content_hash`
> 本侧实现：`backend/app/modules/kb/publication/schema.py` 的 `canonical_content_hash()`；校验入口 `backend/app/modules_api/kb/knowledge/service.py` 的 `verify_content_hash()`
> Java 参考实现：附录 A + 可直接运行的 `java/ContentHashGoldenCheck.java`（JDK 8+，无第三方依赖；v1.2 的三字段口径下 A–F 向量已跑通 `ALL PASS`）
> 本文属「本侧整理，可随复核修订」类，不改写 GSI 原件。代码注释中的待办编号 **Q9** 即指本单。

---

## 一、为什么要单独确认

v3 契约对 `content_hash` 只写到「完整切片集合的内容摘要，**双方按固定序列化规则计算**」，规则本体（参与哪些字段、空值怎么表示、JSON 序列化参数、十六进制大小写、前缀）没有落成文字。

双方各自实现时，任一处细节不同都会得到不同摘要，表现形式是**每次写入都被 409 `STALE_REVISION` 拒绝**，且摘要不可读、无法直接看出差在哪一步。

本文把本侧已实现、已跑通用例的规则逐条摊开，附可复现的自测向量。请 GSI 侧二选一：

1. 确认按本文 R1–R9 实现——规则作为 v4 手册 `content_hash` 的字段脚注；
2. 指出需要调整的条目（见第六节 C1–C11）——本侧只改 `canonical_content_hash()` 一处，不需双方同时改代码之外的地方。

---

## 二、规则正文

| 编号 | 规则 | 说明 / 理由 |
| --- | --- | --- |
| R1 | **参与字段只有 3 个**：`seq`、`heading`、`content` | 三者在提交前由调用方确定；页码是参考信息，不是内容的一部分 |
| R2 | **不参与**：`page_from`、`page_to`、`chunk_id`、`source_type`、`metadata`、以及 `request_id`/`tenant_id`/`user_id`/`revision`/`record_id` 等全部信封字段 | 页码会被修正（重解析、换标注口径），算进摘要会让「只改了页码」表现为内容变更；`chunk_id` 自 v3 起可选、由 AI 分配，GSI 在提交前拿不到 |
| R3 | **键集合恒定**：每条切片都固定输出 3 个键，字段缺省时输出 JSON `null`，不省略键 | 省略键与 `null` 若被区别对待，会产生第二种摘要 |
| R4 | **显式 `null` 与字段缺省等价** | `"heading": null` 与不传 `heading` 得到同一摘要 |
| R5 | **排序**：按 `seq` 作数值升序排列；请求里 `chunks` 数组的物理顺序不影响结果 | 摘要只表达"切片集合"，不表达"传输顺序" |
| R6 | **序列化**：UTF-8 编码的 JSON 数组；键按字典序（`sort_keys`）；紧凑分隔符（`,` 与 `:` 后无空格）；**非 ASCII 字符原样输出、不做 `\uXXXX` 转义** | 等价于 Python `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))` |
| R7 | **摘要**：对上一步的字节串取 SHA-256，取**小写**十六进制 64 位，加前缀 `sha256:`，因此定长 **71 字符** | 与契约示例值形状 `sha256:...` 一致 |
| R8 | **比较**：字符串全等；本侧容忍首尾空白（比较前 `strip()`），大小写敏感 | 大写十六进制、缺前缀、多前缀都会被判不一致 |
| R9 | **适用范围**：只用于 03.1 / 03.3 的整包摘要；03.4 删除不带摘要。AI 侧库内的切片级 `sha256(content)` 是内部字段，不出现在任何接口 | 避免把"整包摘要"与"逐片摘要"混为一谈 |

> R3、R6 是最容易踩的两处：省略空键、或把中文转义成 `\uXXXX`，都会得到另一个合法但不同的摘要。

---

## 三、参考实现

本侧 Python 实现（切换日后的目标口径，可整段复制；当前源码仍含页码，切换时同步改为下列三字段）：

```python
import hashlib
import json

ENTRY_HASH_FIELDS = ("seq", "heading", "content")


def canonical_content_hash(chunks) -> str:
    rows = [{name: chunk.get(name) for name in ENTRY_HASH_FIELDS} for chunk in chunks]
    rows.sort(key=lambda row: int(row["seq"]))
    serialized = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(serialized.encode("utf-8")).hexdigest()
```

其他语言落地时，只需保证字节级等价；最容易出错的三点：

| 语言 | 注意 |
| --- | --- |
| Java | **本次对接的主要场景**。Jackson / Gson 的默认行为与本文有 5 处不一致（null 省略、HTML 转义、字段顺序、缩进、非 ASCII 转义），逐条对策见附录 A；建议直接用 `java/ContentHashGoldenCheck.java` 的显式序列化写法 |
| Go | `encoding/json` 默认按结构体字段顺序输出且会转义 `<>&`，需显式按字典序组装或用 map + 自定义转义 |
| .NET | `System.Text.Json` 默认转义非 ASCII（`JavaScriptEncoder.UnsafeRelaxedJsonEscaping` 可关闭） |

判定方法：用第四节的 A–F 向量逐条比对，全部命中即视为一致。Java 侧可直接运行附录 A 的自测程序，输出 `ALL PASS` 即通过。

---

## 四、黄金样本（自测向量）

以下值由本侧真实实现输出（生成用的一次性脚本不入库，向量已内联于本节，可直接照抄自测）。A–F 六组已用 Python 实现与附录 A 的 Java 自测程序**交叉验证一致**（2026-11-30，按 v1.2 三字段口径重算）；G 是把 A 的同一输入按错误口径（中文转义成 `\uXXXX`）序列化后的反例，只在 Python 侧生成，用于区分转义口径。中间序列化串即 R6 的产物，先比对它、再比对摘要，能立刻定位差异落在排序、空值还是转义上。

### A 契约示例最小集（含 heading；请求里带 page_from / page_to，但不参与）

输入 `chunks`（注意 `page_from` / `page_to` 仍可传，只是不进摘要）：

```json
[
  {
    "seq": 1,
    "heading": "VPN 申请流程",
    "content": "在服务台提交 VPN 申请，由负责人审核后开通账号。",
    "page_from": 1,
    "page_to": 1
  }
]
```

中间序列化串（只有 `content` / `heading` / `seq` 三个键）：

```json
[{"content":"在服务台提交 VPN 申请，由负责人审核后开通账号。","heading":"VPN 申请流程","seq":1}]
```

摘要：`sha256:fee259878a99e26345a9c75dcc47e4cc87bed977211809143847ecfb51620e12`

### B 只传必填字段（heading 缺省）

输入 `chunks`：

```json
[{ "seq": 1, "content": "重置密码：在自助门户提交工单，5 分钟内生效。" }]
```

中间序列化串：

```json
[{"content":"重置密码：在自助门户提交工单，5 分钟内生效。","heading":null,"seq":1}]
```

摘要：`sha256:86e0ae60d0e1257c6a0543a9d9c4c22b6a82375b16e93a2ce49406ee357159ae`

### C 输入顺序颠倒（seq=2 在前，验证按 seq 排序）

输入 `chunks`：

```json
[
  { "seq": 2, "heading": "二", "content": "第二段。" },
  { "seq": 1, "heading": "一", "content": "第一段。" }
]
```

中间序列化串：

```json
[{"content":"第一段。","heading":"一","seq":1},{"content":"第二段。","heading":"二","seq":2}]
```

摘要：`sha256:45dc1d78f73cb0a002b92380504911596b350e58166dfa7ed04ffc8b611d3e14`

### D 显式 null 与缺省等价

输入 `chunks`：

```json
[{ "seq": 1, "heading": null, "content": "无小标题正文。" }]
```

摘要：`sha256:406b37a8a3a826beee615fe908600e228adb0580167583cbfc282391773e58d2`

（中间串与 B 结构相同，仅正文不同。）

### E chunk_id 与页码都不参与摘要

输入 `chunks`（与 A 同一集合，多传 `chunk_id`，并把页码改成 9）：

```json
[
  {
    "chunk_id": "rec-demo-001:1",
    "seq": 1,
    "heading": "VPN 申请流程",
    "content": "在服务台提交 VPN 申请，由负责人审核后开通账号。",
    "page_from": 9,
    "page_to": 9
  }
]
```

摘要：`sha256:fee259878a99e26345a9c75dcc47e4cc87bed977211809143847ecfb51620e12`（**与 A 完全相同**——页码从 1 改成 9 也不影响，正是本版要证明的事）

### F 空集合（仅规则完备性自测）

03.1/03.3 的 `chunks` 非空是硬校验（空集合直接 400，见第五节），此向量只用于验证序列化实现本身：

- 中间串：`[]`
- 摘要：`sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`

### G 反例：`ensure_ascii=True`（错误口径，用于区分）

同样输入 A，若把中文转义成 `\uXXXX`：

```json
[{"content":"\u5728\u670d\u52a1\u53f0\u63d0\u4ea4 VPN \u7533\u8bf7\uff0c\u7531\u8d1f\u8d23\u4eba\u5ba1\u6838\u540e\u5f00\u901a\u8d26\u53f7\u3002","heading":"VPN \u7533\u8bf7\u6d41\u7a0b","seq":1}]
```

摘要会变成 `sha256:c2ff4a9c57b1a8992cf22ac2773c130b817bb955eb0ebc4e88e6fb38ac31b239`，与 A 不同。命中这一组说明转义口径不一致。

---

## 五、本侧校验行为（对接时需要知道）

| 阶段 | 条件 | 返回 |
| --- | --- | --- |
| 正文解析 | `chunks` 为空；`seq` 未从 1 连续编号；已传的 `chunk_id` 在本次集合内重复 | 400 `INVALID_REQUEST` |
| 摘要比对 | 请求 `content_hash` 与按 R1–R7 重算值不等 | 409 `STALE_REVISION`，message 为「content_hash 与本次切片集合不一致，请按审批通过的完整切片重新计算后提交。」 |
| 落库 | 摘要一致且业务校验通过 | 201 + 回执，`content_hash` **原样回显**请求值 |

三条对接影响：

1. **409 不写任何数据**：事务整体回滚，幂等预约被释放，可用**同一** `request_id` + 修正后的正文重试。
2. **首次成功后改正文必须换 `request_id`**：同一 ID 换正文返回 409 `IDEMPOTENCY_CONFLICT`，与本单规则无关但常被混为一谈。
3. **共享表里的摘要少前缀**：AI 侧 `sbp_ai_kb_revision.content_hash` 是 `varchar(64)`，只存 64 位十六进制；接口与回执始终是 71 字符带 `sha256:` 前缀。若 GSI 直接查共享表核对，需自行补前缀。

已知边界：页码不参与摘要后，`page_from` / `page_to` 的取值不再影响 409 判定——只改页码不会触发摘要不一致。本侧按「依据页」口径产出，`page_to` 恒等于 `page_from`，因此契约「`page_to` 不小于 `page_from`」不会被违反。

---

## 六、待你方确认的 11 项

| 编号 | 确认项 | 本侧默认做法 |
| --- | --- | --- |
| C1 | 参与字段白名单是否就是 `seq/heading/content`（**页码不参与**） | 是 |
| C2 | `chunk_id` 不参与摘要 | 是（v3 前提下无替代：提交前双方都拿不到新切片的 ID） |
| C3 | `source_type` 不参与摘要（02 解析结果返回该字段，但 03.1/03.3 请求不接受、也不算摘要） | 是 |
| C4 | 缺省字段输出 `null`、不省略键 | 是 |
| C5 | 显式 `null` 与缺省等价 | 是 |
| C6 | 非 ASCII 原样输出（不转义） | 是（第四节的 G 组专门用来校验这一点） |
| C7 | 键字典序 + 无空格分隔符 + 按 `seq` 排序 | 是 |
| C8 | 前缀 `sha256:` + 小写十六进制，定长 71 | 是 |
| C9 | 摘要不一致时的错误码：维持 409 `STALE_REVISION`，还是改用专码？<br>（v3 §六.03.1 的 409 示例 message 是"知识基线已发生变化"，与本侧实际 message 不同，同一码承载两种原因） | 维持 409 `STALE_REVISION`，message 说明具体原因 |
| C10 | 确认后是否将 R1–R9 写入 v4 手册 `content_hash` 字段说明（避免下一次实现再分叉） | 建议写入 |
| C11 | **页码不参与摘要的切换日**：字段集合变更不可双向兼容，需双方同日生效；切换日前后同一份内容的摘要不同，跨日比对会误判为「内容变更」 | 切换日由双方共同确定；切换前冻结跨日比对，存量历史摘要不回溯 |

---

## 七、确认回执（请 GSI 填写）

| 项 | 内容 |
| --- | --- |
| 确认人 / 角色 | |
| 确认日期 | |
| 结论 | ☐ 全部同意（按 R1–R9 实现）　☐ 需调整（请列条目号：） |
| 需调整条目与替代口径 | |
| 是否在 v4 手册补写规则 | ☐ 是　☐ 否 |
| 联调期对齐方式 | ☐ 以第四节 A–F 全绿为准　☐ 其他： |

---

## 附录 A：Java 侧落地要点

完整可运行版本见同目录 `java/ContentHashGoldenCheck.java`（JDK 8+，只依赖 JDK，不引 Jackson/Gson）。它用**显式拼接**的方式产出 R6 的字节串，绕开序列化库的默认行为差异，自带第四节 A–F 断言。

### A.1 必须显式处理的 5 个默认行为

| # | 库 / 默认行为 | 后果 | 对策 |
| --- | --- | --- | --- |
| 1 | Gson：`new Gson()` **不输出 null 字段** | B/D 组摘要不同（`heading` 键直接消失） | `new GsonBuilder().serializeNulls()` |
| 2 | Gson：默认开启 HTML 安全转义，把 `<` `>` `&` `=` `'` 写成 `\u003c` 等 | 正文含 HTML 富文本（知识库常见）时摘要不同 | `disableHtmlEscaping()` |
| 3 | Jackson：POJO 按**声明顺序**输出，不是字典序 | 键序成 `seq,heading,content`，摘要不同 | 用 `ObjectNode` 按 `content/heading/seq` 顺序 `put`；或开启 `MapperFeature.SORT_PROPERTIES_ALPHABETICALLY` |
| 4 | Jackson / Gson：全局开启缩进（`INDENT_OUTPUT` / `setPrettyPrinting`） | 插入换行与空格，摘要不同 | 摘要专用的 `ObjectMapper`/`Gson` 实例不得开启缩进 |
| 5 | Jackson：`ESCAPE_NON_ASCII` 被开启（或 `CharacterEscapes` 自定义） | 中文变 `\uXXXX`，命中第四节反例 G | 保持默认（不转义非 ASCII），也不要用自定义转义器 |

### A.2 Jackson 关键片段

```java
ObjectMapper mapper = new ObjectMapper();
mapper.disable(SerializationFeature.INDENT_OUTPUT);   // 默认即紧凑，显式关掉防全局配置污染

ArrayNode rows = mapper.createArrayNode();
for (Chunk c : sortedBySeq(chunks)) {
    ObjectNode node = mapper.createObjectNode();
    node.put("content", c.content);      // 插入顺序 = 输出顺序，必须字典序
    node.put("heading", c.heading);      // put(String, (String) null) 写入 null，键不丢
    node.put("seq", c.seq);              // 页码不进摘要，这里不要 put page_from / page_to
    rows.add(node);
}
String serialized = mapper.writeValueAsString(rows);
```

### A.3 Gson 关键片段

```java
Gson gson = new GsonBuilder()
        .serializeNulls()          // 不写会省略 null 键
        .disableHtmlEscaping()     // 不写会把 < > & = ' 转成 \u00XX
        .create();

// 字段顺序 = 类中声明顺序，按 content/heading/seq 声明；页码字段不传进来。
// 序列化实例同样不得开启 setPrettyPrinting。
```

### A.4 其它易错点

- **数值类型**：`seq` 用整型（int / Integer / long 均可）；用 `double`、`BigDecimal`、`Number` 反射取值可能输出 `1.0` 或带标度，摘要不同。
- **只投影 3 个字段**：不要把整个 DTO（含 `chunkId`、`sourceType`、`pageFrom`/`pageTo`、租户、时间）丢进摘要函数，多一个键摘要就变。
- **字符集**：`getBytes(StandardCharsets.UTF_8)`，不要用平台默认编码。
- **源文件编码**：样本常量含中文，编译必须 `javac -encoding UTF-8`，否则常量乱码会导致误判为 FAIL。

### A.5 自测命令与预期输出

```
javac -encoding UTF-8 ContentHashGoldenCheck.java
java ContentHashGoldenCheck
```

```
[PASS] A 契约示例最小集
[PASS] B 只传必填字段（null 填充，不省略键）
[PASS] C 输入顺序颠倒（按 seq 排序）
[PASS] D 显式 null 与缺省等价
[PASS] E chunk_id 与页码不参与摘要（与 A 同值）
[PASS] F 空集合（仅规则自测）
ALL PASS
```

---

## 附：变更记录

| 版本 | 日期 | 内容 |
| --- | --- | --- |
| v1.0 | 2026-11-26 | 首版：规则 R1–R9、参考实现、6 组黄金样本与 1 组反例、校验行为、10 项待确认 |
| v1.1 | 2026-11-26 | 针对 GSI 使用 Java：新增附录 A（Jackson/Gson 5 处默认行为差异、关键片段、易错点）与可直接运行的 Java 自测程序，A–F 向量已交叉验证一致 |
| v1.2 | 2026-11-30 | **页码退出摘要**：R1 收敛为 `seq`/`heading`/`content` 三字段，R2/R3/R4 与附录 A 同步调整；第四节 A–G 全部向量按新口径重算（E 组改为「chunk_id 与页码都不参与」）；新增 C11（切换日）；Java 自测程序同步改为三字段
