"""确定性判定引擎：两层左折叠规则求值、旅程阶段进度、等待原因与任务卡生成（纯同步函数）。

口径按契约 §9 与 D-09 / D-10 / D-16 / D-19~D-23：条件比较与组折叠不短路（以便暴露
未约定状态值）、缺值一律判假（含 ``ne`` / ``out`` / 日期）、设备字段整条规则逐台求值后
取或、无设备按空设备算一次、五类 ``ref`` 按对象类型解析且要求快照内唯一、非法规则与
未知状态值告警并停推目标节点；旅程原因按 D-23 逐字模板生成并附等待/阻塞尾句。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date

from app.core.logger import logger

from .schema import (
    SHANGHAI_TZ,
    CardAction,
    DecConfigSnapshot,
    DecCondition,
    DecDecision,
    DecDevice,
    DecFacts,
    DecJourneyInstance,
    DecJourneyTemplate,
    DecNode,
    DecRule,
    DecStage,
    DecTaskInstance,
    JourneyState,
    TaskCard,
)

#: field → 值域种类（决定允许的运算符与取值归一方式）
_FIELD_KINDS: dict[str, str] = {
    "department": "department",
    "position": "string",
    "region": "string",
    "status": "status",
    "accountStatus": "accountStatus",
    "onboardDate": "date",
    "days": "number",
    "today": "date",
    "due": "date",
    "journey": "string",
    "progress": "number",
    "stage": "string",
    "task": "string",
    "deviceType": "string",
    "deviceStatus": "string",
    "sent": "date",
    "received": "date",
    "sentDays": "number",
}

#: field → 契约归源（source 可省略，提供时必须与字段归源一致）
_FIELD_SOURCES: dict[str, str] = {
    "department": "employee",
    "position": "employee",
    "region": "employee",
    "status": "employee",
    "accountStatus": "employee",
    "onboardDate": "time",
    "days": "time",
    "today": "time",
    "due": "time",
    "journey": "journey",
    "progress": "journey",
    "stage": "stage",
    "task": "task",
    "deviceType": "device",
    "deviceStatus": "device",
    "sent": "device",
    "received": "device",
    "sentDays": "device",
}

#: 各类值域允许的运算符
_OPS_BY_KIND: dict[str, frozenset[str]] = {
    "department": frozenset({"eq", "ne", "in", "out"}),
    "string": frozenset({"eq", "ne"}),
    "status": frozenset({"eq", "ne"}),
    "accountStatus": frozenset({"eq", "ne"}),
    "number": frozenset({"eq", "ne", "gt", "ge", "lt", "le"}),
    "date": frozenset({"eq", "ne", "gt", "ge", "lt", "le"}),
}

_VALID_SOURCES = frozenset({"employee", "device", "time", "journey", "stage", "task"})
_VALID_JOINS = frozenset({"AND", "OR"})
_VALID_ACTIONS = frozenset({"ASSIGN_TASK", "UNLOCK_TASK", "COMPLETE_TASK", "ALLOW_MANUAL"})
_VALID_COMPLETIONS = frozenset({"EMPLOYEE_CONFIRM", "EXTERNAL_EVENT", "HYBRID"})
_DEVICE_FIELDS = frozenset({"deviceType", "deviceStatus", "sent", "received", "sentDays"})
_PAUSE_COMPLETIONS = frozenset({"EXTERNAL_EVENT", "HYBRID"})
_STATUS_VALUES = frozenset({"在职", "ACTIVE"})
_ACCOUNT_STATUS_VALUES = frozenset({"有效", "ACTIVE"})
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_EMPTY_JOURNEY_REASON = "当前旅程暂无计分任务。"
_COMPLETED_JOURNEY_REASON = "所有必需任务均已完成。"
_READY_REASON = "已满足办理条件"
#: 等待/阻塞原因池（设计 §5.7 / Q23），旅程原因尾句与 ``gaps`` 共用
_WAIT_DEVICE = "设备尚未发放或签收"
_WAIT_PREREQUISITE = "前置任务尚未完成"
_WAIT_CONDITION = "办理条件尚未满足"
_WAIT_AUTO_COMPLETE = "根据办理规则自动完成中"


class _CompileInvalid(Exception):
    """规则编译期非法（D-09 / D-21 / D-23）：整条规则停推其目标节点。"""


class _RuntimeInvalid(Exception):
    """运行期发现未约定的非空状态值（D-23）：停推当前规则的目标节点。"""


@dataclass(frozen=True)
class _CompiledCondition:
    """编译后的单条件：值已按字段类型归一，引用目标已解析。"""

    join: str
    field: str
    kind: str
    op: str
    value: object
    ref_node_id: str | None = None
    ref_template_id: str | None = None
    ref_stage_id: str | None = None


@dataclass(frozen=True)
class _CompiledGroup:
    """编译后的条件组。"""

    join: str
    conditions: tuple[_CompiledCondition, ...]


@dataclass(frozen=True)
class _CompiledRule:
    """编译后的启用规则。"""

    index: int
    id: str
    action: str
    targets: tuple[str, ...]
    groups: tuple[_CompiledGroup, ...]
    has_device_field: bool


@dataclass(frozen=True)
class _TemplateCompiled:
    """旅程模板与其阶段映射（阶段 ID → (阶段, 在模板 stages 中的数组下标)）。"""

    template: DecJourneyTemplate
    stages: dict[str, tuple[DecStage, int]]


@dataclass(frozen=True)
class _CompileIndex:
    """规则编译所需的快照索引与重名集合。"""

    templates: dict[str, _TemplateCompiled]
    stages_global: dict[str, tuple[DecJourneyTemplate, DecStage, int]]
    nodes: dict[str, DecNode]
    ambiguous_templates: frozenset[str]
    ambiguous_stages: frozenset[str]
    ambiguous_nodes: frozenset[str]


@dataclass(frozen=True)
class _CompiledSnapshot:
    """一次判定使用的快照编译结果。"""

    templates: dict[str, _TemplateCompiled]
    stages_global: dict[str, tuple[DecJourneyTemplate, DecStage, int]]
    nodes: dict[str, DecNode]
    nodes_by_template_stage: dict[tuple[str, str], tuple[DecNode, ...]]
    blocked_nodes: frozenset[str]
    rules_by_node: dict[str, tuple[_CompiledRule, ...]]


@dataclass(frozen=True)
class _JourneyMetrics:
    """单个旅程实例的进度与阶段判定结果。"""

    progress: int
    completed: bool
    current_stage_id: str | None
    reason: str
    scored_node_ids: frozenset[str]


def _parse_strict_date(value: str | None) -> date | None:
    """严格解析 ``YYYY-MM-DD``；空值、空串或非该格式一律按缺失返回 None。"""
    if value is None or not value:
        return None
    if _DATE_PATTERN.fullmatch(value) is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _present_text(value: str | None) -> tuple[bool, object]:
    """非空字符串视为存在，None / 空串 / 纯空白按缺失处理。"""
    if value is None or not value.strip():
        return False, None
    return True, value


def _fold(values: list[bool], joins: list[str]) -> bool:
    """两层左折叠：首项 join 忽略，其余按 AND / OR 连接累计值与当前值。"""
    if not values:
        return False
    result = values[0]
    for index in range(1, len(values)):
        if joins[index] == "OR":
            result = result or values[index]
        else:
            result = result and values[index]
    return result


def _compare(left: object, right: object, op: str) -> bool:
    """按运算符比较两个同类型值（缺失已在取值层提前返回假）。"""
    if op == "eq":
        return bool(left == right)
    if op == "ne":
        return bool(left != right)
    if op == "gt":
        return bool(left > right)  # type: ignore[operator]
    if op == "ge":
        return bool(left >= right)  # type: ignore[operator]
    if op == "lt":
        return bool(left < right)  # type: ignore[operator]
    if op == "le":
        return bool(left <= right)  # type: ignore[operator]
    return False


def _compile_condition(condition: DecCondition, index_data: _CompileIndex) -> _CompiledCondition:
    """校验并编译单条件；任何非法都抛 ``_CompileInvalid``。"""
    if condition.join not in _VALID_JOINS:
        raise _CompileInvalid(f"非法 join={condition.join}")
    field = condition.field
    kind = _FIELD_KINDS.get(field)
    if kind is None:
        raise _CompileInvalid(f"未知字段 field={field}")
    if condition.op not in _OPS_BY_KIND[kind]:
        raise _CompileInvalid(f"字段 {field} 不支持运算符 op={condition.op}")
    source = condition.source
    expected_source = _FIELD_SOURCES[field]
    if source is not None and source not in _VALID_SOURCES:
        raise _CompileInvalid(f"未知来源 source={source}")
    if source is not None and source != expected_source:
        raise _CompileInvalid(f"来源与字段不匹配 field={field} source={source}")

    raw = condition.value
    value: object
    if kind in {"department", "string"}:
        if not isinstance(raw, str):
            raise _CompileInvalid(f"字段 {field} 条件值类型非法")
        value = raw
    elif kind == "status":
        if not isinstance(raw, str) or raw not in _STATUS_VALUES:
            raise _CompileInvalid(f"字段 {field} 条件值未约定")
        value = "在职"
    elif kind == "accountStatus":
        if not isinstance(raw, str) or raw not in _ACCOUNT_STATUS_VALUES:
            raise _CompileInvalid(f"字段 {field} 条件值未约定")
        value = "有效"
    elif kind == "number":
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise _CompileInvalid(f"字段 {field} 条件值类型非法")
        value = raw
    else:
        if not isinstance(raw, str):
            raise _CompileInvalid(f"字段 {field} 条件值类型非法")
        if raw == "today":
            value = "today"
        else:
            parsed = _parse_strict_date(raw)
            if parsed is None:
                raise _CompileInvalid(f"字段 {field} 条件值不是合法日期")
            value = parsed

    ref = condition.ref
    ref_node_id: str | None = None
    ref_template_id: str | None = None
    ref_stage_id: str | None = None
    if field in {"due", "task"}:
        if not ref:
            raise _CompileInvalid(f"字段 {field} 缺少 ref")
        if ref in index_data.ambiguous_nodes:
            raise _CompileInvalid(f"字段 {field} 引用节点重名 ref={ref}")
        if ref not in index_data.nodes:
            raise _CompileInvalid(f"字段 {field} 引用节点不存在 ref={ref}")
        ref_node_id = ref
    elif field in {"journey", "progress"}:
        if not ref:
            raise _CompileInvalid(f"字段 {field} 缺少 ref")
        if ref in index_data.ambiguous_templates:
            raise _CompileInvalid(f"字段 {field} 引用模板重名 ref={ref}")
        if ref not in index_data.templates:
            raise _CompileInvalid(f"字段 {field} 引用模板不存在 ref={ref}")
        ref_template_id = ref
    elif field == "stage":
        if not ref:
            raise _CompileInvalid("字段 stage 缺少 ref")
        if ref in index_data.ambiguous_stages:
            raise _CompileInvalid(f"字段 stage 引用阶段重名 ref={ref}")
        if ref not in index_data.stages_global:
            raise _CompileInvalid(f"字段 stage 引用阶段不存在 ref={ref}")
        ref_stage_id = ref

    return _CompiledCondition(
        join=condition.join,
        field=field,
        kind=kind,
        op=condition.op,
        value=value,
        ref_node_id=ref_node_id,
        ref_template_id=ref_template_id,
        ref_stage_id=ref_stage_id,
    )


def _compile_rule(index: int, rule: DecRule, index_data: _CompileIndex) -> _CompiledRule:
    """校验并编译整条规则（动作、组与条件、设备维度标记）。"""
    if rule.action not in _VALID_ACTIONS:
        raise _CompileInvalid(f"未知动作 action={rule.action}")
    if not rule.groups:
        raise _CompileInvalid("规则缺少条件组")
    groups: list[_CompiledGroup] = []
    has_device_field = False
    for group in rule.groups:
        if group.join not in _VALID_JOINS:
            raise _CompileInvalid(f"非法 join={group.join}")
        if not group.conditions:
            raise _CompileInvalid("条件组为空")
        conditions: list[_CompiledCondition] = []
        for condition in group.conditions:
            compiled = _compile_condition(condition, index_data)
            if compiled.field in _DEVICE_FIELDS:
                has_device_field = True
            conditions.append(compiled)
        groups.append(_CompiledGroup(join=group.join, conditions=tuple(conditions)))
    targets = tuple(dict.fromkeys(rule.target_node_ids))
    return _CompiledRule(
        index=index,
        id=rule.id,
        action=rule.action,
        targets=targets,
        groups=tuple(groups),
        has_device_field=has_device_field,
    )


def _compile_snapshot(snapshot: DecConfigSnapshot) -> _CompiledSnapshot:
    """编译快照：剔除重名对象、校验规则并产出节点/规则索引。"""
    journey_counts = Counter(item.id for item in snapshot.journeys)
    templates: dict[str, _TemplateCompiled] = {}
    for journey in snapshot.journeys:
        if journey.id in templates:
            continue
        if journey_counts[journey.id] > 1:
            logger.warning("预测 03 旅程模板 ID 重复，取首条：journey_id={}", journey.id)
        stages: dict[str, tuple[DecStage, int]] = {}
        for stage_index, stage in enumerate(journey.stages):
            if stage.id not in stages:
                stages[stage.id] = (stage, stage_index)
        templates[journey.id] = _TemplateCompiled(template=journey, stages=stages)

    stage_counts: Counter[str] = Counter()
    for compiled_template in templates.values():
        for stage in compiled_template.template.stages:
            stage_counts[stage.id] += 1
    stages_global: dict[str, tuple[DecJourneyTemplate, DecStage, int]] = {}
    for compiled_template in templates.values():
        for stage_id, (stage, stage_index) in compiled_template.stages.items():
            if stage_counts[stage_id] == 1:
                stages_global[stage_id] = (compiled_template.template, stage, stage_index)

    node_counts = Counter(node.id for node in snapshot.nodes)
    nodes: dict[str, DecNode] = {}
    node_indexes: dict[str, int] = {}
    for node_index, node in enumerate(snapshot.nodes):
        if node.id in nodes:
            continue
        if node_counts[node.id] > 1:
            logger.warning("预测 03 节点 ID 重复，取首条：node_id={}", node.id)
        compiled_template = templates.get(node.journey_id)
        if compiled_template is None or node.stage_id not in compiled_template.stages:
            logger.warning(
                "预测 03 节点归属无效，已忽略：node_id={} journey_id={} stage_id={}",
                node.id,
                node.journey_id,
                node.stage_id,
            )
            continue
        nodes[node.id] = node
        node_indexes[node.id] = node_index

    blocked: set[str] = set()
    for node in nodes.values():
        if node.completion not in _VALID_COMPLETIONS:
            logger.warning(
                "预测 03 节点 completion 非法，已停推：node_id={} completion={}",
                node.id,
                node.completion,
            )
            blocked.add(node.id)

    grouped: dict[tuple[str, str], list[tuple[int, int, DecNode]]] = {}
    for node_id, node in nodes.items():
        sort_order = node.order if node.order is not None else node_indexes[node_id]
        grouped.setdefault((node.journey_id, node.stage_id), []).append(
            (sort_order, node_indexes[node_id], node)
        )
    nodes_by_template_stage: dict[tuple[str, str], tuple[DecNode, ...]] = {}
    for key, items in grouped.items():
        items.sort(key=lambda item: (item[0], item[1]))
        nodes_by_template_stage[key] = tuple(item[2] for item in items)

    index_data = _CompileIndex(
        templates=templates,
        stages_global=stages_global,
        nodes=nodes,
        ambiguous_templates=frozenset(
            item_id for item_id, count in journey_counts.items() if count > 1
        ),
        ambiguous_stages=frozenset(
            item_id for item_id, count in stage_counts.items() if count > 1
        ),
        ambiguous_nodes=frozenset(
            item_id for item_id, count in node_counts.items() if count > 1
        ),
    )

    rule_lists: dict[str, list[_CompiledRule]] = {node_id: [] for node_id in nodes}
    for rule_index, rule in enumerate(snapshot.rules):
        targets = tuple(dict.fromkeys(rule.target_node_ids))
        try:
            compiled_rule = _compile_rule(rule_index, rule, index_data)
        except _CompileInvalid as exc:
            logger.warning(
                "预测 03 规则非法，已停推目标节点：rule_id={} reason={} target_node_ids={}",
                rule.id,
                exc,
                list(targets),
            )
            blocked.update(targets)
            continue
        for target in compiled_rule.targets:
            if target not in nodes:
                logger.warning(
                    "预测 03 规则目标节点不存在，已忽略：rule_id={} target_node_id={}",
                    rule.id,
                    target,
                )
                continue
            rule_lists[target].append(compiled_rule)

    rules_by_node = {node_id: tuple(items) for node_id, items in rule_lists.items()}
    return _CompiledSnapshot(
        templates=templates,
        stages_global=stages_global,
        nodes=nodes,
        nodes_by_template_stage=nodes_by_template_stage,
        blocked_nodes=frozenset(blocked),
        rules_by_node=rules_by_node,
    )


class _Evaluator:
    """一次判定请求的求值上下文：解析事实、计算进度与阶段、求值规则并生成卡片。"""

    def __init__(self, snapshot: DecConfigSnapshot, facts: DecFacts) -> None:
        self._facts = facts
        self._compiled = _compile_snapshot(snapshot)
        self._today = facts.as_of.astimezone(SHANGHAI_TZ).date()
        self._accepted: list[DecJourneyInstance] = []
        self._tasks_by_instance: dict[str, dict[str, DecTaskInstance]] = {}
        self._template_first_instance: dict[str, DecJourneyInstance] = {}
        self._known_task_refs: set[str] = set()
        self._metrics: dict[str, _JourneyMetrics] = {}
        self._waiting_by_instance: dict[str, list[tuple[DecNode, str]]] = {}
        self._gaps: list[str] = []
        self._task_status_cache: dict[tuple[str, str], str | None] = {}
        self._task_in_progress: set[tuple[str, str]] = set()
        self._rule_truth_cache: dict[int, bool] = {}
        self._rule_in_progress: set[int] = set()
        self._blocked_nodes: set[str] = set(self._compiled.blocked_nodes)
        self._resolve_facts()
        self._compute_journey_metrics()
        self._compute_waiting()

    @property
    def known_task_refs(self) -> set[str]:
        """04 事实中出现过的全部任务引用（用于 CHAT 追问不存在时的告警判断）。"""
        return self._known_task_refs

    def _resolve_facts(self) -> None:
        """对齐 03 模板与节点：对不上时告警并跳过/忽略/取首条，不整单报错。"""
        seen_instances: set[str] = set()
        accepted_by_id: dict[str, DecJourneyInstance] = {}
        for instance in self._facts.journeys:
            if instance.instance_id in seen_instances:
                logger.warning(
                    "预测 04 旅程实例重复，取首条：instance_id={}",
                    instance.instance_id,
                )
                continue
            if instance.template_id not in self._compiled.templates:
                logger.warning(
                    "预测 04 旅程模板不在 03，已跳过实例：instance_id={} template_id={}",
                    instance.instance_id,
                    instance.template_id,
                )
                continue
            seen_instances.add(instance.instance_id)
            accepted_by_id[instance.instance_id] = instance
            self._accepted.append(instance)
            self._tasks_by_instance.setdefault(instance.instance_id, {})
            self._template_first_instance.setdefault(instance.template_id, instance)

        seen_tasks: set[tuple[str, str]] = set()
        for task in self._facts.tasks:
            instance = accepted_by_id.get(task.journey_instance_id)
            if instance is None:
                logger.warning(
                    "预测 04 任务所属旅程实例无效，已忽略：task_ref={} journey_instance_id={}",
                    task.task_ref,
                    task.journey_instance_id,
                )
                continue
            node = self._compiled.nodes.get(task.node_id)
            if node is None or node.journey_id != instance.template_id:
                logger.warning(
                    "预测 04 任务节点不匹配，已忽略：task_ref={} journey_instance_id={} node_id={}",
                    task.task_ref,
                    task.journey_instance_id,
                    task.node_id,
                )
                continue
            key = (task.journey_instance_id, task.node_id)
            if key in seen_tasks:
                logger.warning(
                    "预测 04 同一节点任务重复，取首条：journey_instance_id={} node_id={}",
                    task.journey_instance_id,
                    task.node_id,
                )
                continue
            seen_tasks.add(key)
            self._tasks_by_instance[instance.instance_id][task.node_id] = task
            self._known_task_refs.add(task.task_ref)

    def _compute_journey_metrics(self) -> None:
        """按 D-19 计算每个接受实例的进度、完成态、当前阶段与判断原因。"""
        for instance in self._accepted:
            template_compiled = self._compiled.templates[instance.template_id]
            task_map = self._tasks_by_instance.get(instance.instance_id, {})
            entries: list[tuple[DecNode, DecTaskInstance]] = []
            for node_id, task in task_map.items():
                node = self._compiled.nodes.get(node_id)
                if node is not None:
                    entries.append((node, task))
            required_entries = [(node, task) for node, task in entries if node.required]
            scored = required_entries if required_entries else entries
            total = len(scored)
            scored_node_ids = frozenset(node.id for node, _ in scored)
            if total == 0:
                self._metrics[instance.instance_id] = _JourneyMetrics(
                    progress=0,
                    completed=False,
                    current_stage_id=None,
                    reason=_EMPTY_JOURNEY_REASON,
                    scored_node_ids=scored_node_ids,
                )
                continue
            completed_count = sum(1 for _, task in scored if task.completed)
            if completed_count == total:
                self._metrics[instance.instance_id] = _JourneyMetrics(
                    progress=100,
                    completed=True,
                    current_stage_id=None,
                    reason=_COMPLETED_JOURNEY_REASON,
                    scored_node_ids=scored_node_ids,
                )
                continue
            incomplete = [(node, task) for node, task in scored if not task.completed]

            def stage_rank(entry: tuple[DecNode, DecTaskInstance]) -> tuple[int, int]:
                stage, stage_index = template_compiled.stages[entry[0].stage_id]
                return (stage.order, stage_index)

            current_node = min(incomplete, key=stage_rank)[0]
            current_stage = template_compiled.stages[current_node.stage_id][0]
            self._metrics[instance.instance_id] = _JourneyMetrics(
                progress=completed_count * 100 // total,
                completed=False,
                current_stage_id=current_stage.id,
                reason=f"{current_stage.name}必需任务尚未完成。",
                scored_node_ids=scored_node_ids,
            )

    def _waiting_reason(self, instance: DecJourneyInstance, node: DecNode) -> str | None:
        """判定当前阶段未完成节点是否在等待/阻塞，并返回原因池中的固定短语。

        优先级：前置未完成 → 自动完成规则等待回写 → 解锁条件未满足（纯设备条件
        归设备池）→ 混合/自动节点的人工签收设备条件未满足。可推荐卡且无等待返回 None。

        Args:
            instance: 节点所属的接受旅程实例。
            node: 当前阶段内需检查的 03 节点。

        Returns:
            str | None: 命中原因池的固定短语；节点被停推或可正常办理时为 None。
        """
        if node.id in self._blocked_nodes:
            return None
        if not self._parents_completed(instance, node):
            return _WAIT_PREREQUISITE
        rules = self._compiled.rules_by_node.get(node.id, ())
        truth_by_rule = [(rule, self._rule_truth(rule)) for rule in rules]
        if node.id in self._blocked_nodes:
            return None
        if node.completion in _PAUSE_COMPLETIONS and any(
            truth for rule, truth in truth_by_rule if rule.action == "COMPLETE_TASK"
        ):
            return _WAIT_AUTO_COMPLETE
        unlock_pairs = [
            (rule, truth) for rule, truth in truth_by_rule if rule.action == "UNLOCK_TASK"
        ]
        if unlock_pairs and not any(truth for _, truth in unlock_pairs):
            failed_rules = [rule for rule, truth in unlock_pairs if not truth]
            if failed_rules and all(rule.has_device_field for rule in failed_rules):
                return _WAIT_DEVICE
            return _WAIT_CONDITION
        if node.completion == "HYBRID":
            manual_pairs = [
                (rule, truth) for rule, truth in truth_by_rule if rule.action == "ALLOW_MANUAL"
            ]
            if manual_pairs and not any(truth for _, truth in manual_pairs):
                if any(rule.has_device_field for rule, _truth in manual_pairs):
                    return _WAIT_DEVICE
        return None

    def _compute_waiting(self) -> None:
        """按当前阶段顺序收集每个实例的等待/阻塞节点与去重保序的 ``gaps``。"""
        for instance in self._accepted:
            metrics = self._metrics[instance.instance_id]
            waiting: list[tuple[DecNode, str]] = []
            if not metrics.completed and metrics.current_stage_id is not None:
                task_map = self._tasks_by_instance.get(instance.instance_id, {})
                stage_nodes = self._compiled.nodes_by_template_stage.get(
                    (instance.template_id, metrics.current_stage_id),
                    (),
                )
                for node in stage_nodes:
                    task = task_map.get(node.id)
                    if task is None or task.completed:
                        continue
                    reason = self._waiting_reason(instance, node)
                    if reason is not None:
                        waiting.append((node, reason))
            self._waiting_by_instance[instance.instance_id] = waiting

        gaps: list[str] = []
        seen_reasons: set[str] = set()
        for instance in self._accepted:
            filtered = [
                (node, reason)
                for node, reason in self._waiting_by_instance.get(instance.instance_id, [])
                if node.id not in self._blocked_nodes
            ]
            self._waiting_by_instance[instance.instance_id] = filtered
            for _node, reason in filtered:
                if reason not in seen_reasons:
                    seen_reasons.add(reason)
                    gaps.append(reason)
        self._gaps = gaps

    def gaps(self) -> list[str]:
        """返回本次判定收集到的去重保序等待原因短语（供话术只读视图与测试断言）。"""
        return list(self._gaps)

    def _stage_status(self, template_id: str, stage_id: str) -> str | None:
        """按模板首个接受实例计算阶段状态：completed / current / upcoming。"""
        instance = self._template_first_instance.get(template_id)
        if instance is None:
            return None
        metrics = self._metrics.get(instance.instance_id)
        if metrics is None:
            return None
        if metrics.completed:
            return "completed"
        if metrics.current_stage_id == stage_id:
            return "current"
        stage_nodes = self._compiled.nodes_by_template_stage.get((template_id, stage_id), ())
        scored_nodes = [node for node in stage_nodes if node.id in metrics.scored_node_ids]
        if not scored_nodes:
            return "upcoming"
        task_map = self._tasks_by_instance.get(instance.instance_id, {})
        if all(task_map.get(node.id) is not None and task_map[node.id].completed for node in scored_nodes):
            return "completed"
        return "upcoming"

    def _device_field(self, field: str, device: DecDevice | None) -> tuple[bool, object]:
        """取设备维度字段值；无设备或字段缺失返回假。"""
        if device is None:
            return False, None
        if field == "deviceType":
            return _present_text(device.type)
        if field == "deviceStatus":
            return _present_text(device.status)
        if field == "sent":
            parsed = _parse_strict_date(device.issued_on)
            return (True, parsed) if parsed is not None else (False, None)
        if field == "received":
            parsed = _parse_strict_date(device.received_on)
            return (True, parsed) if parsed is not None else (False, None)
        if field == "sentDays":
            parsed = _parse_strict_date(device.issued_on)
            if parsed is None:
                return False, None
            return True, (self._today - parsed).days
        return False, None

    def _field(self, condition: _CompiledCondition, device: DecDevice | None) -> tuple[bool, object]:
        """按归源取条件字段的当前值；缺失返回 ``(False, None)``，非法状态抛 ``_RuntimeInvalid``。"""
        field = condition.field
        employee = self._facts.employee
        if field == "department":
            department_ids = employee.department_ids
            if not department_ids:
                return False, None
            return True, department_ids
        if field == "position":
            return _present_text(employee.position)
        if field == "region":
            return _present_text(employee.region)
        if field == "status":
            raw_status = employee.employment_status
            if raw_status is None or not raw_status.strip():
                return False, None
            if raw_status in _STATUS_VALUES:
                return True, "在职"
            raise _RuntimeInvalid("员工在职状态值未约定")
        if field == "accountStatus":
            raw_account_status = employee.account_status
            if raw_account_status is None or not raw_account_status.strip():
                return False, None
            if raw_account_status in _ACCOUNT_STATUS_VALUES:
                return True, "有效"
            raise _RuntimeInvalid("员工账号状态值未约定")
        if field == "today":
            return True, self._today
        if field == "onboardDate":
            parsed = _parse_strict_date(employee.entry_date)
            return (True, parsed) if parsed is not None else (False, None)
        if field == "days":
            parsed = _parse_strict_date(employee.entry_date)
            if parsed is None:
                return False, None
            return True, (self._today - parsed).days + 1
        if field == "due":
            if condition.ref_node_id is None:
                return False, None
            node = self._compiled.nodes.get(condition.ref_node_id)
            if node is None or node.journey_id not in self._template_first_instance:
                return False, None
            parsed = _parse_strict_date(node.due)
            return (True, parsed) if parsed is not None else (False, None)
        if field in {"journey", "progress"}:
            if condition.ref_template_id is None:
                return False, None
            instance = self._template_first_instance.get(condition.ref_template_id)
            if instance is None:
                return False, None
            metrics = self._metrics.get(instance.instance_id)
            if metrics is None:
                return False, None
            if field == "journey":
                return True, ("completed" if metrics.completed else "active")
            return True, metrics.progress
        if field == "stage":
            if condition.ref_stage_id is None:
                return False, None
            entry = self._compiled.stages_global.get(condition.ref_stage_id)
            if entry is None:
                return False, None
            template, stage, _stage_index = entry
            status = self._stage_status(template.id, stage.id)
            return (True, status) if status is not None else (False, None)
        if field == "task":
            if condition.ref_node_id is None:
                return False, None
            node = self._compiled.nodes.get(condition.ref_node_id)
            if node is None:
                return False, None
            instance = self._template_first_instance.get(node.journey_id)
            if instance is None:
                return False, None
            status = self._task_status(instance, node.id)
            return (True, status) if status is not None else (False, None)
        return self._device_field(field, device)

    def _parents_completed(self, instance: DecJourneyInstance, node: DecNode) -> bool:
        """父节点强制依赖：全部父节点必须在同模板有有效定义且已完成。"""
        task_map = self._tasks_by_instance.get(instance.instance_id, {})
        for parent_id in node.parent_ids:
            parent = self._compiled.nodes.get(parent_id)
            if parent is None or parent.journey_id != instance.template_id:
                return False
            parent_task = task_map.get(parent_id)
            if parent_task is None or not parent_task.completed:
                return False
        return True

    def _task_status(self, instance: DecJourneyInstance, node_id: str) -> str | None:
        """推导任务状态：completed / pending / locked；缺任务或循环引用返回 None。"""
        key = (instance.instance_id, node_id)
        if key in self._task_status_cache:
            return self._task_status_cache[key]
        if key in self._task_in_progress:
            return None
        task_map = self._tasks_by_instance.get(instance.instance_id, {})
        task = task_map.get(node_id)
        node = self._compiled.nodes.get(node_id)
        if task is None or node is None or node.journey_id != instance.template_id:
            return None
        if task.completed:
            self._task_status_cache[key] = "completed"
            return "completed"
        if not self._parents_completed(instance, node):
            self._task_status_cache[key] = "locked"
            return "locked"
        unlock_rules = [
            rule
            for rule in self._compiled.rules_by_node.get(node_id, ())
            if rule.action == "UNLOCK_TASK"
        ]
        if not unlock_rules:
            self._task_status_cache[key] = "pending"
            return "pending"
        self._task_in_progress.add(key)
        try:
            truths = [self._rule_truth(rule) for rule in unlock_rules]
        finally:
            self._task_in_progress.discard(key)
        status = "pending" if any(truths) else "locked"
        self._task_status_cache[key] = status
        return status

    def _eval_condition(self, condition: _CompiledCondition, device: DecDevice | None) -> bool:
        """单条件求值：缺值一律为假（含 ne / out / 日期比较）。"""
        present, current = self._field(condition, device)
        if not present:
            return False
        if condition.kind == "department":
            member = condition.value in current  # type: ignore[operator]
            if condition.op in {"eq", "in"}:
                return member
            return not member
        if condition.kind == "date":
            target: object = self._today if condition.value == "today" else condition.value
            return _compare(current, target, condition.op)
        return _compare(current, condition.value, condition.op)

    def _eval_group(self, group: _CompiledGroup, device: DecDevice | None) -> bool:
        """组内全量求值后左折叠（不短路）。"""
        values = [self._eval_condition(condition, device) for condition in group.conditions]
        joins = [condition.join for condition in group.conditions]
        return _fold(values, joins)

    def _eval_rule(self, rule: _CompiledRule, device: DecDevice | None) -> bool:
        """组间全量求值后左折叠（不短路）；设备维度按单台设备计算整条表达式。"""
        group_results = [self._eval_group(group, device) for group in rule.groups]
        joins = [group.join for group in rule.groups]
        return _fold(group_results, joins)

    def _rule_truth(self, rule: _CompiledRule) -> bool:
        """求值整条规则（按设备取或）；运行期非法停推目标节点并记假。"""
        cached = self._rule_truth_cache.get(rule.index)
        if cached is not None:
            return cached
        if rule.index in self._rule_in_progress:
            return False
        self._rule_in_progress.add(rule.index)
        invalid = False
        truths: list[bool] = []
        try:
            if rule.has_device_field and self._facts.devices:
                devices: list[DecDevice | None] = list(self._facts.devices)
            else:
                devices = [None]
            for device in devices:
                try:
                    truths.append(self._eval_rule(rule, device))
                except _RuntimeInvalid as exc:
                    invalid = True
                    self._blocked_nodes.update(rule.targets)
                    logger.warning(
                        "预测 03 规则运行期非法，已停推目标节点：rule_id={} reason={} target_node_ids={}",
                        rule.id,
                        exc,
                        list(rule.targets),
                    )
                    break
        finally:
            self._rule_in_progress.discard(rule.index)
        result = False if invalid else any(truths)
        self._rule_truth_cache[rule.index] = result
        return result

    def _actions_for(
        self,
        node: DecNode,
        truth_by_rule: list[tuple[_CompiledRule, bool]],
    ) -> list[CardAction]:
        """按 completion 与 ALLOW_MANUAL 命中情况映射卡片动作（Q22）。"""
        if node.completion == "EMPLOYEE_CONFIRM":
            return [CardAction(code="COMPLETE_TASK", label="确认完成")]
        if node.completion == "HYBRID":
            manual_hit = any(
                truth for rule, truth in truth_by_rule if rule.action == "ALLOW_MANUAL"
            )
            if manual_hit:
                return [CardAction(code="CONFIRM_RECEIPT", label="确认签收")]
        return []

    def _card_reason(
        self,
        node: DecNode,
        stage: DecStage,
        truth_by_rule: list[tuple[_CompiledRule, bool]],
    ) -> str:
        """生成卡片确定性推荐原因（设计 §5.7）。"""
        if any(
            truth
            for rule, truth in truth_by_rule
            if rule.action in {"UNLOCK_TASK", "ALLOW_MANUAL"}
        ):
            return _READY_REASON
        if node.parent_ids:
            parent = self._compiled.nodes.get(node.parent_ids[0])
            parent_title = parent.title if parent is not None else node.parent_ids[0]
            return f"前置任务「{parent_title}」已完成"
        return f"{stage.name}可办理"

    def _build_card(
        self,
        instance: DecJourneyInstance,
        stage: DecStage,
        node: DecNode,
        task_map: dict[str, DecTaskInstance],
    ) -> TaskCard | None:
        """按解锁、暂停与父依赖口径构造单张卡；不应推荐时返回 None。"""
        if node.id in self._blocked_nodes:
            return None
        task = task_map.get(node.id)
        if task is None or task.completed:
            return None
        if not self._parents_completed(instance, node):
            return None
        rules = self._compiled.rules_by_node.get(node.id, ())
        truth_by_rule = [(rule, self._rule_truth(rule)) for rule in rules]
        if node.id in self._blocked_nodes:
            return None
        unlock_pairs = [
            (rule, truth) for rule, truth in truth_by_rule if rule.action == "UNLOCK_TASK"
        ]
        if unlock_pairs and not any(truth for _, truth in unlock_pairs):
            return None
        complete_hit = any(
            truth for rule, truth in truth_by_rule if rule.action == "COMPLETE_TASK"
        )
        if node.completion in _PAUSE_COMPLETIONS and complete_hit:
            return None
        matched_rule_ids: list[str] = []
        seen_rule_ids: set[str] = set()
        for rule, truth in truth_by_rule:
            if truth and rule.id not in seen_rule_ids:
                seen_rule_ids.add(rule.id)
                matched_rule_ids.append(rule.id)
        return TaskCard(
            type="TASK",
            journey_instance_id=instance.instance_id,
            stage_id=node.stage_id,
            node_id=node.id,
            task_ref=task.task_ref,
            title=node.title,
            description=node.instructions,
            reason=self._card_reason(node, stage, truth_by_rule),
            matched_rule_ids=matched_rule_ids,
            actions=self._actions_for(node, truth_by_rule),
        )

    def journey_states(self) -> list[JourneyState]:
        """按接受实例顺序产出旅程状态视图；active 原因在存在等待/阻塞时追加尾句。"""
        states: list[JourneyState] = []
        for instance in self._accepted:
            metrics = self._metrics[instance.instance_id]
            current_stage_ids = (
                [metrics.current_stage_id] if metrics.current_stage_id is not None else []
            )
            reason = metrics.reason
            if not metrics.completed and metrics.current_stage_id is not None:
                waiting = self._waiting_by_instance.get(instance.instance_id, [])
                if waiting:
                    node, wait_reason = waiting[0]
                    reason = f"{reason}其中「{node.title}」等待{wait_reason}。"
            states.append(
                JourneyState(
                    journey_instance_id=instance.instance_id,
                    current_stage_ids=current_stage_ids,
                    completed=metrics.completed,
                    reason=reason,
                )
            )
        return states

    def cards(self) -> list[TaskCard]:
        """生成可推荐任务卡：旅程实例顺序 → 阶段 (order, 下标) → 节点排序。"""
        cards: list[TaskCard] = []
        for instance in self._accepted:
            template_compiled = self._compiled.templates[instance.template_id]
            task_map = self._tasks_by_instance.get(instance.instance_id, {})
            ordered_stages = sorted(
                template_compiled.stages.values(),
                key=lambda item: (item[0].order, item[1]),
            )
            for stage, _stage_index in ordered_stages:
                stage_nodes = self._compiled.nodes_by_template_stage.get(
                    (template_compiled.template.id, stage.id),
                    (),
                )
                for node in stage_nodes:
                    card = self._build_card(instance, stage, node, task_map)
                    if card is not None:
                        cards.append(card)
        return [card for card in cards if card.node_id not in self._blocked_nodes]


def evaluate(
    snapshot: DecConfigSnapshot,
    facts: DecFacts,
    *,
    scene: str = "HOME",
    message: str = "",
    selected_task_ref: str | None = None,
) -> DecDecision:
    """运行确定性判定引擎，返回旅程状态、可推荐卡片与等待原因短语。

    ``HOME`` 返回可推荐全集；``CHAT`` 未带 ``selected_task_ref`` 同样返回全集，带了则仅保留
    命中的那张卡；存在但不可推荐或不存在时返回空卡片（不存在记 ``WARNING``，不报错）。
    ``gaps`` 为当前阶段等待/阻塞节点的原因池短语，去重保序；``message`` 不参与判定。

    Args:
        snapshot: 03 配置快照。
        facts: 通过版本校验的 04 事实快照。
        scene: 视角场景，``HOME`` 或 ``CHAT``。
        message: 员工消息原文；确定性判定不使用。
        selected_task_ref: CHAT 卡片追问的任务引用；仅 ``CHAT`` 生效。

    Returns:
        DecDecision: 旅程状态列表、按场景过滤后的卡片列表与等待原因短语。
    """
    evaluator = _Evaluator(snapshot, facts)
    journeys = evaluator.journey_states()
    cards = evaluator.cards()
    if scene == "CHAT" and selected_task_ref:
        cards = [card for card in cards if card.task_ref == selected_task_ref]
        if not cards and selected_task_ref not in evaluator.known_task_refs:
            logger.warning(
                "预测 01 CHAT 指定的任务引用不存在：task_ref={}",
                selected_task_ref,
            )
    return DecDecision(journeys=journeys, cards=cards, gaps=evaluator.gaps())
