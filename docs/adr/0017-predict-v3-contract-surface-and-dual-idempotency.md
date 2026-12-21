# 预测 `/v3` 契约面与两套幂等语义（方案 A 两段式）

AI 预测系统的四个契约接口采用与既有 `/v1` 不同的对外面：01/02 为 `POST /v3/dec/chat`、`POST /v3/dec/events`，错误体是仅两键的字符串码 `{"request_id", "error"}` 且无 500 码；03/04 是 AI 以 `ai-service` 身份回查 GSI 的带签 GET。入站两接口的幂等语义也不同：01 以 `request_id` 判重，02 以 `event.id` 判重且事件由类型、主体、发生时间（`occurred_at`）与入职周期（`cycle_ref`）共同标识；其中 `cycle_ref` 只在调用 04 后才知晓，无法在预约前计入摘要。本 ADR 钉住这两处难以回退的外对接口径及为它们选的幂等落法；基座的默认不变特化缝见 ADR-0015。

**Status**: accepted

## Considered Options

- **`/v3` 无前缀挂载面 + 字符串错误体 + 六码并置（采用）**：`router.py` 新增 `dec_router = APIRouter()` 与 `DecRouter = make_contract_router(prefix="/v3/dec", ...)`，挂载开关共用 `CONTRACT_V1_ENABLE`；`DecContractApiRoute` 子类只改渲染与兜底码（未预期异常落 503 `SERVICE_UNAVAILABLE`），保留基座审计与验签。否决「并入 `/v1` 前缀下」：`API_PREFIX="/v1"` 无法承载 `/v3`，且 `/v1` 错误体是对象，混改会波及 kb / voice。
- **01 幂等摘要用规范化 JSON `canonical_json_sha256(payload)`（采用）**：与仓库统一摘要函数一致，键序/空白差异不改变摘要；与签名第 3 行的原始字节摘要分工写在代码注释。否决原始字节 SHA-256：同一 JSON 不同序列化会被判异正文。
- **02 方案 A 两段式（采用）**：第一段以恒可知的身份投影 `{event.id, event.type, event.subject_ref, event.occurred_at}`（`subject_ref` 缺失/空串归一 `""`）做 `reserve` 与摘要，不含 `config_version` / `request_id` / `facts_ref`；命中 `replay` 后由 controller 走自定义回放（不扩展基座），只拉 04 核对 `cycle_ref` / `config_version`。否决方案 B「先拉 04 再 `reserve`」：并发重复事件下两个请求都可能先拉 04，且 `config_version` 进摘要会使「同事件换版本」只能落异正文冲突而非 `VERSION_MISMATCH`。
- **回放只读、不回写台账（采用）**：回放不占新预约、不 release、不改台账行；`result_ref` 额外存 `event_identity`（四元组 + `cycle_ref` + `config_version`）供回放前比对；每次回放现场拷贝首次 `body` 仅替换 `request_id / config_version / facts_ref`，`journeys / answer / cards` 保留首次决定。否决「回放时重算判定」：已成功的决定只执行一次且 `facts_ref` 已绑定旧时点事实，重算会违背幂等语义。

## Consequences

- **比对顺序与失败边界**：02 回放依次判 ① 04 `cycle_ref` 与回执不一致 → 409 `IDEMPOTENCY_CONFLICT`；② 本次请求 `config_version` 与回执不一致 → 409 `VERSION_MISMATCH`；③ 04 `data.config_version` 与本次请求不一致 → 409 `VERSION_MISMATCH`。04 业务 410 透传 `FACTS_EXPIRED`、其他失败 503；台账行一律不动；`event_identity` 缺失或损坏 → 日志告警后 503，不自动重算、不作废台账。
- **`config_version` 的双重角色**：因不进入 02 摘要，版本漂移可用 409 `VERSION_MISMATCH` 表达，而不是笼统的异正文冲突；01 同 `request_id` 换 `config_version` 仍按正文摘要落 `IDEMPOTENCY_CONFLICT`。
- **`subject_ref` 归一**：缺失 / `null` / `""` 统一记为 `""`，不替代为 04 员工主体（04 无员工 ID，服务端无字段可核）；「同一事件对应同一员工与主体」由 GSI 保证并纳入联调对账。
- **`type=2` 快捷链接**：在模型校验与幂等预约之后、出站之前短路 503 `SHORTCUT_UNAVAILABLE`，失败 `release` 不写回执；同 `request_id` 已成功 `type=1` 后再收 `type=2` 先落 409 `IDEMPOTENCY_CONFLICT`。
- **不新建表**：01/02 共用 `sbp_ai_system_idempotency`（`scope='request' / 'event'`），`event_identity` 放 `result_ref` JSONB，不改既有列与基座判定顺序。
- **改动边界**：预测对外错误码、摘要口径、回放分支与 `result_ref` 结构一旦联调即难回头；若 GSI 后续变更 02 事件身份定义或错误码集合，须先改契约再新立 ADR。

## 落地文档同步

`00-document/21-服务大脑-AI 预测系统相关资料/03-技术方案与实现设计/` 的 `00-现有实现基线调研.md` §八、`01-实现方案.md` §二 / §三 / §十二、`README.md` 硬约束已加指针。
