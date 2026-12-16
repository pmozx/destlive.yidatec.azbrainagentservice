# 03 · 后端 · 接口与 Schema 设计

> 号段：BE-200–299 ｜ 适用：`backend/app/api`、`backend/app/modules/**/admin_controller.py`、`backend/app/modules_api/`
> 关联：[21-跨端契约](./21-跨端契约.md)（信封、错误码、分页字段、时间格式）、[05-后端-异常日志与安全](./05-后端-异常日志与安全.md)

**章节 ↔ 编号索引**：

| 章节 | 条款 |
| --- | --- |
| 1 管理端路由与 Schema | BE-201–204 |
| 2 分页、时间、文件与长任务 | BE-205–208 |
| 3 `/v1` 契约路由 | BE-209–212 |

---

## 1. 管理端路由与 Schema

### 【强制】BE-201 管理端路由前缀、标签与端点序号统一

> 来源：项目实践

**规约**：管理端路由挂载在 `/api/v1/<域>/<资源>` 下；`APIRouter` 统一声明 `route_class=ApiLogRoute`、`prefix`（资源名，如 `/parse-jobs`）与 `tags=["NNN-中文名"]`（如 `202-解析任务`）；每个端点 `summary` 以 `NN-` 序号开头（如 `"01-分页查询解析任务"`、`"02-2 从失败步骤重跑解析任务"`）描述业务动作；路径使用小写复数资源名与 `{资源_id}` 参数。

**原因**：`ApiLogRoute` 让整组接口自动获得审计能力；标签与 summary 序号是管理端菜单/文档与评审定位的索引，去掉序号后 OpenAPI 分组顺序会漂移。

**正例**：

```python
KbParseJobRouter = APIRouter(route_class=ApiLogRoute, prefix="/parse-jobs", tags=["202-解析任务"])

@KbParseJobRouter.get("/list", summary="01-分页查询解析任务", response_model=...)
async def get_parse_job_list_controller(...) -> JSONResponse: ...
```

**反例**：

```python
router = APIRouter()

@router.get("/getParseJob")
def list(): ...
```

**执行手段**：人工评审（新增/修改路由声明）。

---

### 【强制】BE-202 路由处理函数签名、响应模型与返回信封统一

> 来源：项目实践

**规约**：

- 路由处理函数命名 `<动作>_<资源>_controller`（[01-后端-命名与代码格式](./01-后端-命名与代码格式.md) BE-003）；
- 数据库会话统一 `db: Annotated[AsyncSession, Depends(db_getter)]`，查询/路径/请求体/表单分别用 `Annotated[..., Query()/Path()/Body()/Form()/File()]` 绑定并写 `description`；
- JSON 端点声明 `response_model=ResponseSchema[...]` 并返回 `SuccessResponse(data=result, msg="...")`；二进制/媒体端点声明 `response_class=Response` 并返回 `build_file_response(...)`。

**原因**：统一签名让路由声明即接口契约（OpenAPI 自动生成），`response_model` 防止出参字段名/类型漂移；返回信封由 `SuccessResponse` 保证五字段固定（X-001）。

**正例**：

```python
@KbParseJobRouter.get(
    "/detail/{job_id}",
    summary="02-查询解析任务详情",
    response_model=ResponseSchema[KbParseJobDetailOutSchema],
)
async def get_parse_job_detail_controller(
    db: Annotated[AsyncSession, Depends(db_getter)],
    job_id: Annotated[str, Path(description="契约 job_id", min_length=1, max_length=64)],
) -> JSONResponse:
    result = await KbParseJobAdminService(db).detail(job_id)
    return SuccessResponse(data=result, msg="获取解析任务详情成功")
```

**反例**：

```python
@router.get("/detail/{job_id}")
async def detail(job_id: str, db: AsyncSession = Depends(db_getter)):
    return await service.detail(job_id)   # 裸返回，无信封
```

**执行手段**：人工评审（新增路由函数签名与返回）。

---

### 【强制】BE-203 Schema 命名与归属：出参一律 `XxxOutSchema`，入参按语义分 `Create/Update/QueryParam`

> 来源：项目实践

**规约**：Pydantic 模型放在同模块 `schema.py`；出参 `XxxOutSchema`（继承 `BaseSchema`，含 `id/uuid/created_time/updated_time` 与 `DateTimeStr` 字段），创建 `XxxCreateSchema`，更新 `XxxUpdateSchema`，查询条件 `XxxQueryParam`（需时间范围时继承 `BaseQueryParam`）。对外响应不得直接返回 ORM Model；列表分页返回 `PageResultSchema[XxxOutSchema]`，其余集合返回 `list[XxxOutSchema]`。

**原因**：Schema 是接口形状的单一声明源（配合 `response_model`）；直接返回 ORM Model 会把数据库列意外暴露为接口字段，后续改表变成破坏性接口变更。

**正例**：

```python
class KbParseJobOutSchema(BaseSchema):
    job_id: str
    status: str
    created_time: DateTimeStr | None = None
```

**反例**：

```python
@router.get("/detail/{job_id}")
async def detail(...) -> KbParseJobModel:   # 暴露 ORM
    ...
```

**执行手段**：人工评审（`schema.py` 与 controller 的 `response_model`）。

---

### 【强制】BE-204 校验规则写在 Schema / 类型层，不在 controller 手写分支

> 来源：项目实践

**规约**：字段长度、范围、枚举、非空、非纯空白等约束写在 Pydantic `Field(...)` 约束或 `field_validator` 中；通用校验复用 `DateTimeStr`、`ensure_non_blank`（`app/core/validator.py`）；路径/查询参数约束写在 `Path(...)`/`Query(...)` 的参数约束里（如 `ge=1`、`max_length=64`）。controller/service 不重复做「如果为空返回 400」这类手写校验。

**原因**：校验写在 Schema 才能进入 OpenAPI 文档并让管理端 `RequestValidationError` 统一映射；手写校验散落会造成同一字段在不同端点校验规则不一致。

**正例**：

```python
class KbParseRetrySchema(BaseModel):
    from_step: str | None = Field(default=None, max_length=64)

@KbParseJobRouter.get("/{job_id}/pages/{page_no}")
async def get_parse_job_page_image_controller(
    job_id: Annotated[str, Path(min_length=1, max_length=64)],
    page_no: Annotated[int, Path(ge=1)],
): ...
```

**反例**：

```python
async def upload_controller(file: UploadFile, resource_type: str = Form(...)):
    if resource_type not in ("document", "faq"):
        raise CustomException(msg="类型错误")
```

**执行手段**：人工评审（controller diff 中的手写校验分支）。

---

## 2. 分页、时间、文件与长任务

### 【强制】BE-205 分页统一使用 `PaginationQueryParam` + `PageResultSchema`

> 来源：项目实践

**规约**：分页入参使用 `page: Annotated[PaginationQueryParam, Depends()]`（字段 `page_no`、`page_size`，`page_size` 约束 `ge=1, le=100`，`order_by` 以 JSON 字符串/数组传递），由 `PageRequest.from_page_param(page)` 转成查询值对象；出参使用 `PageResultSchema[T]`（字段 `page_no`、`page_size`、`total`、`has_next`、`items`）。不得自建另一套分页字段名或把页大小上限写在各端点里。

**原因**：前端列表页与 `useTable.js` 依赖固定分页字段（X-007）；分页上限集中在一处才不会被某端点放宽导致拖库。`order_by` 用 JSON 字符串传递是为了规避 `Depends()` 模式下 `list` 字段被当请求体解析。

**正例**：

```python
@KbParseJobRouter.get("/list", response_model=ResponseSchema[PageResultSchema[KbParseJobOutSchema]])
async def get_parse_job_list_controller(
    db: Annotated[AsyncSession, Depends(db_getter)],
    page: Annotated[PaginationQueryParam, Depends()],
    search: Annotated[KbParseJobQueryParam, Query()],
) -> JSONResponse:
    result = await KbParseJobAdminService(db).page(PageRequest.from_page_param(page), search=search)
    return SuccessResponse(data=result, msg="查询解析任务成功")
```

**反例**：

```python
class MyPageParam(BaseModel):
    page: int = 1
    size: int = 10
# 返回 {"list": [...], "count": 3}
```

**执行手段**：人工评审（分页端点 diff）；`PaginationQueryParam` / `PageResultSchema` 已在 `core/base_schema.py` 单点定义。

---

### 【强制】BE-206 时间入参按业务时区解析，出参统一 `YYYY-MM-DD HH:MM:SS`

> 来源：项目实践

**规约**：库内存 UTC（见 DB-011）；接口层时间字符串统一使用 `app.core.validator.DateTimeStr`（入参接受 `YYYY-MM-DD HH:MM:SS` 按业务时区解析，出参按 `DATETIME_DISPLAY_FMT` 序列化为 `YYYY-MM-DD HH:MM:SS`）；裸 `datetime` 若出现在响应 dict 中由 `jsonable_response_content` 统一转换。接口 schema 不直接暴露裸 `datetime` 字段的默认 `isoformat` 输出。

**原因**：项目面向国内业务时区（`settings.TIMEZONE`，默认 `Asia/Shanghai`），入参若按 UTC 解释会让查询区间整体偏 8 小时；展示格式不统一会让前端每个页面各自解析。

**正例**：

```python
class KbParseJobOutSchema(BaseSchema):
    created_time: DateTimeStr | None = None  # 输出 "2026-12-16 10:00:00"
```

**反例**：

```python
class MyOut(BaseModel):
    created_time: datetime   # 默认输出 "2026-12-16T02:00:00+00:00"，与前端约定不一致
```

**执行手段**：`rg -n "DateTimeStr" backend/app/modules` 核对时间字段；人工评审。

---

### 【强制】BE-207 文件上传与下载统一使用校验与 Range 辅助

> 来源：项目实践

**规约**：上传端点使用 `UploadFile` + 白名单后缀/大小上限校验（校验逻辑收敛在服务或公共工具里，file 处理不得写临时文件后忘记清理）；下载/预览类端点使用 `response_class=Response`（或 `JSONResponse` 若返回预签名 URL）并通过 `app/utils/http_range.py` 的 `build_file_response(request, content, media_type=..., filename=...)` 输出，自动支持 `Range`（pdf.js 按块拉取）。文件名不得直接拼进系统路径。

**原因**：Range 支持避免大 PDF 被整包重复下载；统一辅助已处理首字节/总长与媒体类型；路径拼接未校验会产生路径穿越风险。

**正例**：

```python
@KbParseJobRouter.get("/preprocess/{job_id}/preview", response_class=Response)
async def preview_preprocess_pdf_controller(
    request: Request,
    db: Annotated[AsyncSession, Depends(db_getter)],
    job_id: Annotated[str, Path(min_length=1, max_length=64)],
) -> Response:
    content = await KbParseJobAdminService(db).load_preprocess_pdf(job_id, None)
    return build_file_response(request, content, media_type="application/pdf", filename="normalized.pdf")
```

**反例**：

```python
return FileResponse(f"/data/uploads/{file.filename}")
```

**执行手段**：人工评审（上传/下载端点 diff）。

---

### 【强制】BE-208 长任务在响应后异步执行，并用步骤台账暴露进度

> 来源：项目实践（ADR-0014）

**规约**：解析、质检等耗时任务不在请求内同步执行；端点完成同步校验与任务建行后用 `BackgroundTasks.add_task(...)` 触发后台执行，请求立即返回 `SuccessResponse`（如「解析任务已受理」）；任务执行过程写入步骤台账（`core/step_ledger.py`），状态与失败原因落任务表，供管理端查询与从失败步骤重试。后台任务使用独立会话短事务回写状态（[02-后端-分层与模块结构](./02-后端-分层与模块结构.md) BE-104）。

**原因**：请求内同步解析会阻塞 worker、超时后重复提交；台账让「失败在哪一步、重试从哪一步继续」可查可续。

**正例**：

```python
out, request_obj = await KbParseJobAdminService(db).submit_upload(...)
if request_obj is not None:
    background.add_task(run_parse_job, request_obj)
return SuccessResponse(data=out, msg="解析任务已受理")
```

**反例**：

```python
async def upload(...):
    await run_parse_job(job_id)   # 请求内同步跑完整解析
    return SuccessResponse(...)
```

**执行手段**：人工评审（长耗时端点 diff）。

---

## 3. `/v1` 契约路由

### 【强制】BE-209 `/v1` 路由统一使用 `ContractApiRoute`，错误体只从 `modules_api/base/errors.py` 取

> 来源：项目实践 / 团队决策

**规约**：`/v1` 契约路由声明 `APIRouter(route_class=ContractApiRoute, ...)`（`ContractApiRoute` 继承 `ApiLogRoute`，外层把异常换成契约错误体）；错误响应必须通过 `errors.py` 的错误码常量与 `error_body(...)` 构造，错误码 → HTTP 状态映射只认 `ERROR_CODE_STATUS`、`retryable` 只认 `RETRYABLE_CODES`、文案只认 `DEFAULT_MESSAGES`；契约参数校验失败返回 **400 `INVALID_REQUEST`**（不是 422）；不得在 `/v1` 使用管理端 `ResponseSchema` 信封。

**原因**：`/v1` 契约要求裸 JSON/契约错误体，与管理端信封是两套协议（X-013）；错误码、状态码、可重试性若散落在各 controller 手写，契约验收（#01–#15）必然口子各异。

**正例**：

```python
raise CustomException(status_code=404, msg="任务不存在")
# ContractApiRoute 捕获后按 code_for_status(404) → NOT_FOUND 包装为
# {"error": {"code": "NOT_FOUND", "message": "...", "retryable": false}}
```

**反例**：

```python
return JSONResponse(status_code=400, content={"code": "BAD_PARAM", "msg": "参数错误"})
```

**执行手段**：`rg -n "error_body|ContractApiRoute" backend/app/modules_api` 核对；人工评审（`/v1` controller diff）。

---

### 【强制】BE-210 契约出参由响应模型唯一声明，投影纯函数直出响应模型

> 来源：团队决策（ADR-0004）

**规约**：`/v1` 的响应形状由 Pydantic 响应模型唯一声明（`response_model=`）；service 层返回响应模型实例，路由层只做序列化；落台账/审计时用 `model_dump(mode="json")`；`exclude_unset` 与 `exclude_none` 的口径遵循 ADR-0004；需要字段投影时由领域层纯投影函数直接产出响应模型，不在 controller 里拼 dict。

**原因**：响应形状只在一处声明后，快照测试（`tests/stages/m1_contract/v1_response_shape.json`）与契约文档可校验；service 返回 dict 会导致字段增删不可追踪。

**正例**：

```python
@ParseRouter.post("/parse", response_model=ParseAcceptedResponse)
async def create_parse_job_controller(...) -> ParseAcceptedResponse:
    return await parse_service.submit(...)
```

**反例**：

```python
return {"job_id": job.job_id, "status": job.status}   # 无响应模型，字段漂移
```

**执行手段**：人工评审（`/v1` controller 签名）；`tests/stages/m1_contract/` 形状快照（由人决定执行时机）。

---

### 【强制】BE-211 `/v1` 验签、幂等、nonce、审计通过基座依赖接入，不得绕过

> 来源：项目实践 / 团队决策

**规约**：`/v1` 写接口与受保护读接口通过 `modules_api/base/deps.py` 接入契约验签（`signature.py`）、时间戳/nonce（`nonce.py`）、幂等台账（`idempotency.py`，`reserve → processing → complete/release` 状态机）、审计回填（`audit.py` / `set_audit_security`）；controller 不得跳过这些依赖自行放行，也不得自行实现第二套幂等逻辑。路由捕获失败时须 `_failed()` 标记 `request.state.contract_failed`，让 `db_getter` 回滚本次请求事务（BE-104）。

**原因**：验签与幂等是契约安全边界，绕过一个端点就是整条边界破洞；`contract_failed` 标记确保失败请求不会把半写入数据提交。

**正例**：

```python
@ParseRouter.post("/parse", response_model=ParseAcceptedResponse)
async def create_parse_job_controller(
    body: ParseRequest,
    deps: Annotated[ContractDeps, Depends(contract_deps)],
): ...
```

**反例**：

```python
# 自建 request_id 查重表逻辑并提交事务
```

**执行手段**：`rg -n "contract_deps|depends" backend/app/modules_api -g "*controller.py"` 核对；`tests/contract/` 契约用例（由人决定执行时机）。

---

### 【强制】BE-212 接口变更同步 OpenAPI 声明、测试与契约文档；#01–#15 入参出参与错误文案不许变

> 来源：项目实践 / 团队决策

**规约**：新增/修改接口须同提交更新其 `summary`、`response_model`/错误码声明与对应测试；契约 #01–#15 的入参、出参、错误文案不得变更，确需变更须走 ADR 并同步更新 `00-document/11-语音质检需求接口文档 v3（GSI 提供）/` 的契约基线。契约脚本 `tests/contract/run_chat_tests.py` 等由人决定执行时机，验证新代码必须带 `--fresh`（[06-后端-测试](./06-后端-测试.md) BE-507）。

**原因**：契约端点在 GSI 侧已按文档验收，字段或文案任何变化都算契约差异；同步 OpenAPI 声明让管理端/前端能直接依据 schema 接入。

**正例**：

```bash
# 改完契约后可手工验证（不覆盖基线 responses/）
python tests/contract/run_chat_tests.py --fresh
```

**反例**：

```python
# 悄悄把错误文案 "无法解析文件。" 改成 "解析失败"，不跑契约脚本
```

**执行手段**：人工评审 + 契约脚本（人工决定时机）。

---
