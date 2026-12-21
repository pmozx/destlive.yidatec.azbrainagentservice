"""预测 01 对话决策测试公共装置：03/04 样例构造、期望响应体与日志采集桩。

业务域单测（``tests/modules/predict/dec``）与 HTTP 矩阵（``tests/modules_api/predict``）共享
同一套样例数据与期望体，保证两层断言口径逐字一致。样例对应设计评审里的三组事实快照：
首登（017）、同日重开（018）与带设备的第一周（019）。
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

from app.modules.predict.dec.schema import DecConfigSnapshot, DecFacts

#: 默认配置版本（64 位小写十六进制，对应评审样例 03 快照）
CONFIG_VERSION = "990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6"
#: 与默认不同的另一个合法配置版本（版本冲突 / 多版本缓存用例）
OTHER_CONFIG_VERSION = "b" * 64
#: 三组事实快照引用（UUID）
FACTS_REF_OPEN_FIRST = "00000000-0000-4000-8000-000000000017"
FACTS_REF_REOPEN = "00000000-0000-4000-8000-000000000018"
FACTS_REF_DEVICE = "00000000-0000-4000-8000-000000000019"
#: 默认请求编号
DEFAULT_REQUEST_ID = "req-home-1"
#: 02 事件默认编号与规范化后（+08:00）的发生时间
EVENT_ID = "ev-1"
EVENT_OCCURRED_AT = "2026-12-16T09:00:00+08:00"
#: 固定卡片动作（契约文案逐字一致）
COMPLETE_TASK_ACTION = {"code": "COMPLETE_TASK", "label": "确认完成"}
CONFIRM_RECEIPT_ACTION = {"code": "CONFIRM_RECEIPT", "label": "确认签收"}

#: 默认员工档案（销售部华东区、上海、入职日 2026-12-13、在职且账号有效）
_DEFAULT_EMPLOYEE: dict[str, Any] = {
    "department_path": ["销售部", "华东区"],
    "position": "Sales",
    "region": "上海",
    "entry_date": "2026-12-13",
    "employment_status": "ACTIVE",
    "account_status": "ACTIVE",
    "department_ids": ["sales", "east"],
}

#: 默认任务引用与节点映射（顺序即任务表插入序）
_DEFAULT_TASKS: tuple[tuple[str, str], ...] = (
    ("t1", "welcome"),
    ("t2", "mfa"),
    ("t3", "password"),
    ("t4", "tools"),
    ("t5", "receipt"),
)

#: 019 的默认设备列表：已发放的 iPad（sentDays=3 满足签收提醒条件）与已签收电脑
DEVICES_019: list[dict[str, Any]] = [
    {
        "device_ref": "d-ipad",
        "type": "iPad",
        "status": "已发放",
        "issued_on": "2026-12-13",
        "received_on": "",
    },
    {
        "device_ref": "d-pc",
        "type": "电脑",
        "status": "已签收",
        "issued_on": "2026-12-12",
        "received_on": "2026-12-13",
    },
]


class RecordingLogger:
    """收集日志文案的假 logger（用于断言告警文案与「日志不落原文」）。"""

    def __init__(self) -> None:
        self.records: list[str] = []

    def _render(self, message: str, args: tuple[Any, ...]) -> str:
        """把 loguru 风格占位符渲染成最终文案；渲染失败时保留模板本身。"""
        try:
            return message.format(*args)
        except (IndexError, KeyError, ValueError):
            return message

    def info(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 info 级日志。"""
        self.records.append(self._render(message, args))

    def warning(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 warning 级日志。"""
        self.records.append(self._render(message, args))

    def error(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 error 级日志。"""
        self.records.append(self._render(message, args))


def _cond(
    field: str,
    op: str,
    value: Any,
    *,
    join: str = "AND",
    ref: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """构造一条规则条件；可选键仅在显式传入时出现。"""
    entry: dict[str, Any] = {"join": join, "field": field, "op": op, "value": value}
    if ref is not None:
        entry["ref"] = ref
    if source is not None:
        entry["source"] = source
    return entry


def _group(conditions: list[dict[str, Any]], *, join: str = "AND") -> dict[str, Any]:
    """构造一个条件组。"""
    return {"join": join, "conditions": list(conditions)}


def _rule(
    rule_id: str,
    action: str,
    target_node_ids: tuple[str, ...] | list[str],
    groups: list[dict[str, Any]],
    *,
    version: int = 1,
) -> dict[str, Any]:
    """构造一条启用规则。"""
    return {
        "id": rule_id,
        "version": version,
        "action": action,
        "target_node_ids": list(target_node_ids),
        "groups": list(groups),
    }


def _node(
    node_id: str,
    *,
    journey_id: str = "it",
    stage_id: str = "d1",
    title: str,
    required: bool = True,
    completion: str = "EMPLOYEE_CONFIRM",
    parent_ids: tuple[str, ...] | list[str] = (),
    instructions: str = "",
    attachments: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    order: int | None = None,
    due: str = "",
) -> dict[str, Any]:
    """构造一个旅程节点。"""
    return {
        "id": node_id,
        "journey_id": journey_id,
        "stage_id": stage_id,
        "title": title,
        "required": required,
        "completion": completion,
        "parent_ids": list(parent_ids),
        "instructions": instructions,
        "attachments": [dict(item) for item in attachments],
        "order": order,
        "due": due,
    }


def default_journeys() -> list[dict[str, Any]]:
    """默认 03 旅程模板：新员工 IT 准备，含入职首日（d1）与第一周（w1）两个阶段。"""
    return [
        {
            "id": "it",
            "name": "新员工 IT 准备",
            "department_scope": ["*"],
            "position_scope": ["*"],
            "stages": [
                {"id": "d1", "name": "入职首日", "order": 1},
                {"id": "w1", "name": "第一周", "order": 2},
            ],
        }
    ]


def default_nodes() -> list[dict[str, Any]]:
    """默认 03 节点：首登欢迎、MFA、密码重置、工具介绍与 iPad 签收五个节点。"""
    return [
        _node(
            "welcome",
            title="首次触达用户",
            instructions="阅读入职欢迎指引。",
            order=1,
        ),
        _node(
            "mfa",
            title="Authenticator 配置",
            instructions="按指引绑定 K 账号。",
            attachments=[{"file_ref": "file-demo-1", "name": "Authenticator 配置指引.pdf"}],
            order=2,
        ),
        _node(
            "password",
            title="密码重置",
            instructions="完成 MFA 后重置密码。",
            parent_ids=["mfa"],
            order=3,
        ),
        _node(
            "tools",
            stage_id="w1",
            title="常用 IT 工具介绍",
            instructions="查看服务台和常用工具说明。",
            parent_ids=["welcome"],
            order=4,
        ),
        _node(
            "receipt",
            stage_id="w1",
            title="iPad 签收",
            required=False,
            completion="HYBRID",
            parent_ids=["welcome"],
            instructions="核对资产编号，收到 iPad 后确认签收。",
            order=5,
        ),
    ]


def default_rules() -> list[dict[str, Any]]:
    """默认 03 规则：account 解锁 MFA、mix 两层折叠解锁工具、ipad 允许设备签收。"""
    return [
        _rule(
            "account",
            "UNLOCK_TASK",
            ("mfa",),
            [_group([_cond("accountStatus", "eq", "有效")])],
        ),
        _rule(
            "mix",
            "UNLOCK_TASK",
            ("tools",),
            [
                _group(
                    [
                        _cond("region", "eq", "上海", join="AND"),
                        _cond("position", "eq", "Sales", join="OR"),
                        _cond("days", "ge", 2, join="AND"),
                    ],
                    join="AND",
                ),
                _group(
                    [
                        _cond("status", "eq", "在职", join="AND"),
                        _cond("position", "eq", "Engineer", join="AND"),
                    ],
                    join="OR",
                ),
                _group([_cond("accountStatus", "eq", "有效", join="AND")], join="AND"),
            ],
        ),
        _rule(
            "ipad",
            "ALLOW_MANUAL",
            ("receipt",),
            [
                _group(
                    [
                        _cond("deviceType", "eq", "iPad", join="AND"),
                        _cond("deviceStatus", "eq", "已发放", join="AND"),
                        _cond("sentDays", "ge", 3, join="AND"),
                    ]
                )
            ],
        ),
    ]


def config_data(
    *,
    nodes: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    journeys: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """完整 03 配置数据；任一段可覆盖（未覆盖段取默认值的深拷贝）。"""
    return {
        "timezone": "Asia/Shanghai",
        "journeys": default_journeys() if journeys is None else copy.deepcopy(journeys),
        "nodes": default_nodes() if nodes is None else copy.deepcopy(nodes),
        "rules": default_rules() if rules is None else copy.deepcopy(rules),
    }


def config_envelope(
    data: dict[str, Any] | None = None,
    *,
    code: int = 200,
    msg: str = "success",
) -> dict[str, Any]:
    """接口 03 响应外层：``{code, msg, data}``。"""
    return {
        "code": code,
        "msg": msg,
        "data": config_data() if data is None else data,
    }


def facts_data(
    *,
    facts_ref: str = FACTS_REF_OPEN_FIRST,
    config_version: str = CONFIG_VERSION,
    cycle_ref: str = "cycle-20261213",
    as_of: str = "2026-12-13T09:00:00+08:00",
    completed: tuple[str, ...] | list[str] = (),
    devices: list[dict[str, Any]] | None = None,
    employee: dict[str, Any] | None = None,
    journeys: list[dict[str, Any]] | None = None,
    tasks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """完整 04 事实数据；默认首登快照（017），按需覆盖完成态 / 设备 / 员工档案。"""
    employee_data = dict(_DEFAULT_EMPLOYEE)
    if employee is not None:
        employee_data.update(employee)
    completed_set = set(completed)
    task_rows = (
        [
            {
                "task_ref": task_ref,
                "journey_instance_id": "ji1",
                "node_id": node_id,
                "completed": node_id in completed_set or task_ref in completed_set,
            }
            for task_ref, node_id in _DEFAULT_TASKS
        ]
        if tasks is None
        else copy.deepcopy(tasks)
    )
    return {
        "config_version": config_version,
        "facts_ref": facts_ref,
        "cycle_ref": cycle_ref,
        "as_of": as_of,
        "employee": employee_data,
        "journeys": (
            [{"instance_id": "ji1", "template_id": "it"}] if journeys is None else copy.deepcopy(journeys)
        ),
        "tasks": task_rows,
        "devices": [] if devices is None else copy.deepcopy(devices),
    }


def facts_envelope(
    data: dict[str, Any] | None = None,
    *,
    code: int = 200,
    msg: str = "success",
) -> dict[str, Any]:
    """接口 04 响应外层：``{code, msg, data}``。"""
    return {
        "code": code,
        "msg": msg,
        "data": facts_data() if data is None else data,
    }


def facts_open_first_data() -> dict[str, Any]:
    """017 首登事实：全部任务未完成、无设备。"""
    return facts_data()


def facts_reopen_data() -> dict[str, Any]:
    """018 同日重开事实：仅 MFA 已完成。"""
    return facts_data(
        facts_ref=FACTS_REF_REOPEN,
        as_of="2026-12-13T14:00:00+08:00",
        completed=("mfa",),
    )


def facts_device_data(
    *,
    devices: list[dict[str, Any]] | None = None,
    completed: tuple[str, ...] | list[str] = ("welcome", "mfa", "password"),
) -> dict[str, Any]:
    """019 第一周事实：首日三个必需任务已完成，默认带两台设备。"""
    return facts_data(
        facts_ref=FACTS_REF_DEVICE,
        as_of="2026-12-16T09:00:00+08:00",
        completed=completed,
        devices=DEVICES_019 if devices is None else devices,
    )


def snapshot(data: dict[str, Any] | None = None) -> DecConfigSnapshot:
    """03 配置快照模型；不传数据时用默认样例。"""
    return DecConfigSnapshot.model_validate(config_data() if data is None else data)


def facts(data: dict[str, Any] | None = None) -> DecFacts:
    """04 事实快照模型；不传数据时用 017 首登样例。"""
    return DecFacts.model_validate(facts_data() if data is None else data)


def journey(
    journey_instance_id: str,
    current_stage_ids: list[str],
    completed: bool,
    reason: str,
) -> dict[str, Any]:
    """构造响应体 ``journeys[]`` 元素。"""
    return {
        "journey_instance_id": journey_instance_id,
        "current_stage_ids": list(current_stage_ids),
        "completed": completed,
        "reason": reason,
    }


def card(
    *,
    stage_id: str,
    node_id: str,
    task_ref: str,
    title: str,
    description: str,
    reason: str,
    matched_rule_ids: tuple[str, ...] | list[str] = (),
    actions: tuple[dict[str, str], ...] | list[dict[str, str]] = (),
    journey_instance_id: str = "ji1",
) -> dict[str, Any]:
    """构造响应体 ``cards[]`` 元素（``type`` 恒为 ``TASK``）。"""
    return {
        "type": "TASK",
        "journey_instance_id": journey_instance_id,
        "stage_id": stage_id,
        "node_id": node_id,
        "task_ref": task_ref,
        "title": title,
        "description": description,
        "reason": reason,
        "matched_rule_ids": list(matched_rule_ids),
        "actions": [dict(action) for action in actions],
    }


def response_body(
    *,
    request_id: str,
    journeys: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    answer: str,
    config_version: str = CONFIG_VERSION,
    facts_ref: str = FACTS_REF_OPEN_FIRST,
) -> dict[str, Any]:
    """构造 ``POST /v3/dec/chat`` 成功响应体（裸 JSON，无外壳）。"""
    return {
        "request_id": request_id,
        "config_version": config_version,
        "facts_ref": facts_ref,
        "journeys": journeys,
        "answer": answer,
        "cards": cards,
    }


def _welcome_card() -> dict[str, Any]:
    """首登与重开都可见的欢迎任务卡。"""
    return card(
        stage_id="d1",
        node_id="welcome",
        task_ref="t1",
        title="首次触达用户",
        description="阅读入职欢迎指引。",
        reason="入职首日可办理",
        matched_rule_ids=[],
        actions=[COMPLETE_TASK_ACTION],
    )


def expected_open_first_body(request_id: str = DEFAULT_REQUEST_ID) -> dict[str, Any]:
    """017 首登 HOME 期望体：欢迎 + MFA 两张卡与确定性话术。"""
    return response_body(
        request_id=request_id,
        facts_ref=FACTS_REF_OPEN_FIRST,
        journeys=[
            journey(
                "ji1",
                ["d1"],
                False,
                "入职首日必需任务尚未完成。其中「密码重置」等待前置任务尚未完成。",
            )
        ],
        cards=[
            _welcome_card(),
            card(
                stage_id="d1",
                node_id="mfa",
                task_ref="t2",
                title="Authenticator 配置",
                description="按指引绑定 K 账号。",
                reason="已满足办理条件",
                matched_rule_ids=["account"],
                actions=[COMPLETE_TASK_ACTION],
            ),
        ],
        answer="今天可以先办理：首次触达用户、Authenticator 配置。",
    )


def expected_reopen_body(request_id: str = DEFAULT_REQUEST_ID) -> dict[str, Any]:
    """018 同日重开 HOME 期望体：欢迎 + 密码重置两张卡（MFA 已完成不出卡）。"""
    return response_body(
        request_id=request_id,
        facts_ref=FACTS_REF_REOPEN,
        journeys=[journey("ji1", ["d1"], False, "入职首日必需任务尚未完成。")],
        cards=[
            _welcome_card(),
            card(
                stage_id="d1",
                node_id="password",
                task_ref="t3",
                title="密码重置",
                description="完成 MFA 后重置密码。",
                reason="前置任务「Authenticator 配置」已完成",
                matched_rule_ids=[],
                actions=[COMPLETE_TASK_ACTION],
            ),
        ],
        answer="今天可以先办理：首次触达用户、密码重置。",
    )


def expected_device_body(request_id: str = DEFAULT_REQUEST_ID) -> dict[str, Any]:
    """019 第一周 HOME 期望体：常用 IT 工具 + iPad 签收两张卡。"""
    return response_body(
        request_id=request_id,
        facts_ref=FACTS_REF_DEVICE,
        journeys=[journey("ji1", ["w1"], False, "第一周必需任务尚未完成。")],
        cards=[
            card(
                stage_id="w1",
                node_id="tools",
                task_ref="t4",
                title="常用 IT 工具介绍",
                description="查看服务台和常用工具说明。",
                reason="已满足办理条件",
                matched_rule_ids=["mix"],
                actions=[COMPLETE_TASK_ACTION],
            ),
            card(
                stage_id="w1",
                node_id="receipt",
                task_ref="t5",
                title="iPad 签收",
                description="核对资产编号，收到 iPad 后确认签收。",
                reason="已满足办理条件",
                matched_rule_ids=["ipad"],
                actions=[CONFIRM_RECEIPT_ACTION],
            ),
        ],
        answer="今天可以先办理：常用 IT 工具介绍、iPad 签收。",
    )


def expected_chat_selected_body(request_id: str = DEFAULT_REQUEST_ID) -> dict[str, Any]:
    """017 CHAT 指定 ``t2`` 追问期望体：仅 MFA 卡与对话话术。"""
    return response_body(
        request_id=request_id,
        facts_ref=FACTS_REF_OPEN_FIRST,
        journeys=[
            journey(
                "ji1",
                ["d1"],
                False,
                "入职首日必需任务尚未完成。其中「密码重置」等待前置任务尚未完成。",
            )
        ],
        cards=[
            card(
                stage_id="d1",
                node_id="mfa",
                task_ref="t2",
                title="Authenticator 配置",
                description="按指引绑定 K 账号。",
                reason="已满足办理条件",
                matched_rule_ids=["account"],
                actions=[COMPLETE_TASK_ACTION],
            )
        ],
        answer="根据你的情况，可以先办理：Authenticator 配置。",
    )


def new_nonce(prefix: str = "dec") -> str:
    """生成新的 16–128 位合法 nonce。"""
    return f"{prefix}-{uuid.uuid4().hex}"


def expected_event_open_first_body(
    request_id: str = DEFAULT_REQUEST_ID,
    *,
    facts_ref: str = FACTS_REF_OPEN_FIRST,
    event_id: str = EVENT_ID,
) -> dict[str, Any]:
    """02 首登事件期望体：01 首登形状 + 「推荐任务已更新」话术 + 回显 `event_id`。"""
    body = expected_open_first_body(request_id)
    body["facts_ref"] = facts_ref
    body["answer"] = "推荐任务已更新：首次触达用户、Authenticator 配置。"
    body["event_id"] = event_id
    return body


def expected_event_reopen_body(
    request_id: str = DEFAULT_REQUEST_ID,
    *,
    facts_ref: str = FACTS_REF_REOPEN,
    event_id: str = EVENT_ID,
) -> dict[str, Any]:
    """02 完成 MFA 后事件期望体：欢迎 + 密码重置两张卡与事件视角话术。"""
    body = expected_reopen_body(request_id)
    body["facts_ref"] = facts_ref
    body["answer"] = "推荐任务已更新：首次触达用户、密码重置。"
    body["event_id"] = event_id
    return body
