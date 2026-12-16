"""语音质检域 7 张表（``sbp_ai_voice_*``）的元数据口径回归。

只读 SQLAlchemy metadata 与 PostgreSQL 方言 DDL 编译，不连真实数据库：
表名 / 前缀 / 依赖顺序、关键 UNIQUE / CHECK / 索引（含部分索引）、可空性、JSONB 列，
以及 ADR-0012 的目录分层（6 张五层 + 1 张三层）。
"""

from pathlib import Path

from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.sql.schema import Table

import app.modules.voice.bootstrap as voice_bootstrap

#: 语音质检域目录（用于目录分层断言）
VOICE_DIR = Path(voice_bootstrap.__file__).resolve().parent

#: ADR-0012：对外资源五层（controller / service / crud / schema / model）；
#: qc_callback_ledger 因新增管理台只读接口按判据升级由三层升五层
FIVE_LAYER_RESOURCES = ("qc_job", "qc_result", "qc_report", "qc_callback_ledger", "finding", "review")
#: ADR-0012：内部支撑三层（crud / schema / model），不得建空壳 service / controller
THREE_LAYER_RESOURCES = ("qc_step",)


def _tables_by_name() -> dict[str, Table]:
    """按表名索引 ``voice.bootstrap.TABLES``。"""
    return {table.name: table for table in voice_bootstrap.TABLES}


def _unique_column_sets(table: Table) -> set[tuple[str, ...]]:
    """收集表上所有 UNIQUE 约束的列组合。"""
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _check_names(table: Table) -> set[str]:
    """收集表上所有 CHECK 约束的名字。"""
    return {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }


def _check_text(table: Table, name: str) -> str:
    """取指定 CHECK 约束的归一化 SQL 文本（空白折叠为单空格）。"""
    for constraint in table.constraints:
        if isinstance(constraint, CheckConstraint) and constraint.name == name:
            return " ".join(str(constraint.sqltext).split())
    raise AssertionError(f"{table.name} 缺少 CHECK 约束 {name}")


def _indexes(table: Table) -> dict[str, Index]:
    """按索引名索引表上的普通索引。"""
    return {index.name: index for index in table.indexes if index.name}


# ── 表集合 / 前缀 / 依赖顺序 ─────────────────────────────────────────


def test_voice_tables_are_exactly_seven_with_prefix() -> None:
    """voice 域只有 7 张表，且全部遵守 ADR-0001 的 ``sbp_ai_voice_`` 前缀。"""
    tables = _tables_by_name()
    assert len(voice_bootstrap.TABLES) == 7
    assert set(tables) == {
        "sbp_ai_voice_qc_job",
        "sbp_ai_voice_qc_step",
        "sbp_ai_voice_qc_result",
        "sbp_ai_voice_qc_report",
        "sbp_ai_voice_qc_callback_ledger",
        "sbp_ai_voice_finding",
        "sbp_ai_voice_review",
    }
    assert all(table.name.startswith("sbp_ai_voice_") for table in voice_bootstrap.TABLES)


def test_voice_tables_dependency_order_is_pinned() -> None:
    """``TABLES`` 的依赖顺序即契约：主任务在前，台账 / 结果 / 报告 / 发现 / 复核在后。"""
    assert [table.name for table in voice_bootstrap.TABLES] == [
        "sbp_ai_voice_qc_job",
        "sbp_ai_voice_qc_step",
        "sbp_ai_voice_qc_result",
        "sbp_ai_voice_qc_report",
        "sbp_ai_voice_qc_callback_ledger",
        "sbp_ai_voice_finding",
        "sbp_ai_voice_review",
    ]


# ── 表 1 · qc_job ───────────────────────────────────────────────────


def test_qc_job_constraints_and_call_id_nullable() -> None:
    """qc_job：job_id 唯一、interaction_id 普通索引、call_id 可空且主键不用它。"""
    table = _tables_by_name()["sbp_ai_voice_qc_job"]

    assert ("job_id",) in _unique_column_sets(table)
    # interaction_id 允许多次重跑：只有普通索引，不在任何 UNIQUE 约束里
    assert ("interaction_id",) not in _unique_column_sets(table)
    indexes = _indexes(table)
    for name in (
        "ix_sbp_ai_voice_qc_job_interaction_id",
        "ix_sbp_ai_voice_qc_job_batch_id",
        "ix_sbp_ai_voice_qc_job_status_created_time",
        "ix_sbp_ai_voice_qc_job_bus_team_id",
    ):
        assert name in indexes, f"qc_job 缺少索引 {name}"
    assert indexes["ix_sbp_ai_voice_qc_job_status_created_time"].columns.keys() == [
        "status",
        "created_time",
    ]
    assert _check_names(table) >= {
        "ck_sbp_ai_voice_qc_job_status",
        "ck_sbp_ai_voice_qc_job_scoring_policy",
    }
    assert "scoring_policy IS NULL OR scoring_policy = 'exclude_not_applicable_v1'" in _check_text(
        table, "ck_sbp_ai_voice_qc_job_scoring_policy"
    )

    # 无录音语义 + Q14′ 裁决：call_id 可空，物理主键仍是 Mixin 的 id
    assert table.c["call_id"].nullable is True
    assert table.c["call_id"].name not in [column.name for column in table.primary_key.columns]
    assert [column.name for column in table.primary_key.columns] == ["id"]


def test_qc_job_jsonb_and_defaults() -> None:
    """qc_job 的契约数组/对象落 JSONB，非空载荷带 DDL 默认值。"""
    table = _tables_by_name()["sbp_ai_voice_qc_job"]
    for name in ("tickets", "interaction", "assignment_context", "recording", "options", "rule_set_snapshot"):
        assert isinstance(table.c[name].type, JSONB), f"qc_job.{name} 必须是 JSONB"
    assert table.c["tickets"].nullable is False
    assert table.c["tickets"].server_default is not None
    assert table.c["interaction"].nullable is False
    assert table.c["assignment_context"].nullable is False
    assert table.c["recording"].nullable is True
    assert table.c["call_id"].nullable is True


# ── 表 2 · qc_result ────────────────────────────────────────────────


def test_qc_result_not_scored_check_and_uniques() -> None:
    """qc_result：与 qc_job 1:1、result_id 唯一，not_scored 时 total_score 必须 NULL。"""
    table = _tables_by_name()["sbp_ai_voice_qc_result"]

    assert ("job_id",) in _unique_column_sets(table)
    assert ("result_id",) in _unique_column_sets(table)
    assert _check_names(table) >= {
        "ck_sbp_ai_voice_qc_result_status",
        "ck_sbp_ai_voice_qc_result_scoring_status",
        "ck_sbp_ai_voice_qc_result_not_scored_shape",
        "ck_sbp_ai_voice_qc_result_review_status",
    }
    assert "scoring_status = 'scored' OR total_score IS NULL" in _check_text(
        table, "ck_sbp_ai_voice_qc_result_not_scored_shape"
    )
    assert table.c["total_score"].nullable is True
    assert table.c["scoring_status"].nullable is False
    assert table.c["scoring_status"].server_default is not None

    indexes = _indexes(table)
    assert "ix_sbp_ai_voice_qc_result_review_status" in indexes
    assert "ix_sbp_ai_voice_qc_result_final_grade" in indexes


def test_qc_result_jsonb_columns() -> None:
    """qc_result 的判定载荷全部是 JSONB。"""
    table = _tables_by_name()["sbp_ai_voice_qc_result"]
    for name in (
        "rule_results",
        "category_results",
        "dimension_scores",
        "summary",
        "related_tickets",
        "defects",
        "risks",
        "undetermined",
        "consistency_checks",
    ):
        assert isinstance(table.c[name].type, JSONB), f"qc_result.{name} 必须是 JSONB"
    assert table.c["rule_results"].nullable is False
    assert table.c["category_results"].nullable is False
    assert table.c["summary"].nullable is False


# ── 表 3 · qc_report ────────────────────────────────────────────────


def test_qc_report_uniques_and_indexes() -> None:
    """qc_report：job_id / report_id 双唯一，按 interaction_id 与团队+时间可查。"""
    table = _tables_by_name()["sbp_ai_voice_qc_report"]
    assert ("job_id",) in _unique_column_sets(table)
    assert ("report_id",) in _unique_column_sets(table)

    indexes = _indexes(table)
    assert "ix_sbp_ai_voice_qc_report_interaction_id" in indexes
    assert indexes["ix_sbp_ai_voice_qc_report_team_created"].columns.keys() == [
        "bus_team_id",
        "created_time",
    ]
    assert isinstance(table.c["payload"].type, JSONB)
    assert table.c["payload"].nullable is False
    assert table.c["rendered_html"].nullable is True


# ── 表 4 · qc_step（三层） ──────────────────────────────────────────


def test_qc_step_unique_partial_index_and_step_enum() -> None:
    """qc_step：每 attempt 每 step 一行；看门狗部分索引只覆盖 running 行。"""
    table = _tables_by_name()["sbp_ai_voice_qc_step"]
    assert ("job_id", "attempt", "step") in _unique_column_sets(table)

    indexes = _indexes(table)
    assert indexes["ix_sbp_ai_voice_qc_step_job_attempt_seq"].columns.keys() == [
        "job_id",
        "attempt",
        "seq",
    ]
    partial = indexes["ix_sbp_ai_voice_qc_step_running_started"]
    assert partial.columns.keys() == ["started_time"]
    assert partial.dialect_options["postgresql"]["where"] is not None
    assert "".join(str(partial.dialect_options["postgresql"]["where"]).split()) == "status='running'"

    assert _check_names(table) >= {
        "ck_sbp_ai_voice_qc_step_status",
        "ck_sbp_ai_voice_qc_step_step",
    }
    step_check = _check_text(table, "ck_sbp_ai_voice_qc_step_step")
    for step in (
        "fetch_recording",
        "asr",
        "get_rule_catalog",
        "select_release",
        "judge_rules",
        "aggregate",
        "build_report",
        "dispatch_callback",
    ):
        assert f"'{step}'" in step_check, f"qc_step.step CHECK 缺少 {step}"
    assert isinstance(table.c["output"].type, JSONB)


# ── 表 5 · qc_callback_ledger（三层） ───────────────────────────────


def test_qc_callback_ledger_unique_job_attempt() -> None:
    """qc_callback_ledger：一 job 多 attempt，每次尝试一行；status / callback_kind 受 CHECK 约束。"""
    table = _tables_by_name()["sbp_ai_voice_qc_callback_ledger"]
    assert ("job_id", "attempt") in _unique_column_sets(table)
    indexes = _indexes(table)
    assert "ix_sbp_ai_voice_qc_callback_ledger_status" in indexes
    assert "ix_sbp_ai_voice_qc_callback_ledger_started" in indexes
    assert _check_names(table) >= {
        "ck_sbp_ai_voice_qc_callback_ledger_status",
        "ck_sbp_ai_voice_qc_callback_ledger_kind",
    }
    assert isinstance(table.c["request_payload"].type, JSONB)
    assert isinstance(table.c["response_body"].type, JSONB)
    assert table.c["started_time"].nullable is False
    assert table.c["started_time"].server_default is not None


# ── 表 6 · finding / 表 7 · review ──────────────────────────────────


def test_finding_constraints_and_indexes() -> None:
    """finding：finding_id 唯一，scope / severity / status 三组 CHECK 与筛选索引就位。"""
    table = _tables_by_name()["sbp_ai_voice_finding"]
    assert ("finding_id",) in _unique_column_sets(table)
    indexes = _indexes(table)
    assert indexes["ix_sbp_ai_voice_finding_status_severity"].columns.keys() == ["status", "severity"]
    assert "ix_sbp_ai_voice_finding_type" in indexes
    assert _check_names(table) >= {
        "ck_sbp_ai_voice_finding_severity",
        "ck_sbp_ai_voice_finding_status",
        "ck_sbp_ai_voice_finding_scope",
    }
    assert isinstance(table.c["scope_ref"].type, JSONB)
    assert isinstance(table.c["evidence"].type, JSONB)


def test_review_constraints_and_indexes() -> None:
    """review：review_id 唯一，reviewer_role 可空但非空时受 CHECK 约束。"""
    table = _tables_by_name()["sbp_ai_voice_review"]
    assert ("review_id",) in _unique_column_sets(table)
    indexes = _indexes(table)
    assert "ix_sbp_ai_voice_review_job_id" in indexes
    assert "ix_sbp_ai_voice_review_status" in indexes
    assert indexes["ix_sbp_ai_voice_review_reviewer_created"].columns.keys() == [
        "reviewer_id",
        "created_time",
    ]
    assert _check_names(table) >= {
        "ck_sbp_ai_voice_review_type",
        "ck_sbp_ai_voice_review_status",
        "ck_sbp_ai_voice_review_role",
    }
    assert "reviewer_role IS NULL OR reviewer_role IN ('agent','supervisor','admin')" in _check_text(
        table, "ck_sbp_ai_voice_review_role"
    )
    assert table.c["rule_id"].nullable is True
    assert table.c["reviewer_role"].nullable is True
    assert isinstance(table.c["original_value"].type, JSONB)
    assert isinstance(table.c["corrected_value"].type, JSONB)


# ── PostgreSQL 方言 DDL 编译烟测 ────────────────────────────────────


def test_postgresql_ddl_compiles_for_all_tables_and_indexes() -> None:
    """7 张表与全部索引能在 PostgreSQL 方言下编译出 DDL（JSONB 默认值 / 部分索引不炸）。"""
    dialect = postgresql.dialect()
    for table in voice_bootstrap.TABLES:
        table_ddl = str(CreateTable(table).compile(dialect=dialect))
        assert "CREATE TABLE" in table_ddl
        if any(isinstance(column.type, JSONB) for column in table.columns):
            assert "JSONB" in table_ddl.upper()
        for index in table.indexes:
            index_ddl = str(CreateIndex(index).compile(dialect=dialect))
            assert "CREATE " in index_ddl and "INDEX " in index_ddl
            if index.dialect_options["postgresql"]["where"] is not None:
                assert "WHERE" in index_ddl.upper()


# ── ADR-0012 分层骨架 ───────────────────────────────────────────────


def test_resource_directories_follow_adr_0012_layering() -> None:
    """6 张五层资源有 controller / service；1 张三层资源不得建空壳 service / controller。"""
    for resource in FIVE_LAYER_RESOURCES:
        directory = VOICE_DIR / resource
        for filename in ("__init__.py", "model.py", "schema.py", "crud.py", "service.py", "controller.py"):
            assert (directory / filename).is_file(), f"五层资源 {resource} 缺少 {filename}"

    for resource in THREE_LAYER_RESOURCES:
        directory = VOICE_DIR / resource
        for filename in ("__init__.py", "model.py", "schema.py", "crud.py"):
            assert (directory / filename).is_file(), f"三层资源 {resource} 缺少 {filename}"
        for filename in ("service.py", "controller.py"):
            assert not (directory / filename).exists(), f"三层资源 {resource} 不应有 {filename}"
