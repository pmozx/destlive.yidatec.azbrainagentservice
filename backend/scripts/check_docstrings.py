"""docstring 与返回值标注闸门。

规则与理由见 ``docs/standards/01-后端-命名与代码格式.md`` 与 ``docs/adr/0003``。

用法:
    python backend/scripts/check_docstrings.py            # 只看本次改动碰到的函数
    python backend/scripts/check_docstrings.py --all      # 全量体检
    python backend/scripts/check_docstrings.py 路径 ...    # 整文件检查指定文件或目录

范围口径:

- **R5（返回值标注）是全局硬规则**，任何时候都全量报告，且全仓必须为零；
- R1 / R3 / R4 / R7 只报告「本次改动碰到的函数」——改到哪个函数，那个函数就要合规，
  没碰过的存量债不报（2026-12-16 实测存量 R1 134 + R3 363 处，全量红等于没有闸门）；
- 路由处理函数（被 ``.get`` / ``.post`` 等装饰）不查 R3：它们的契约由 Pydantic schema
  与 OpenAPI 承载，再要求给 ``request`` / ``payload`` 写参数说明只会产出复述签名的废话；
- 函数体内嵌套定义的 ``wrapper`` / ``dependency`` 不算公开函数，由外层函数的 docstring 覆盖。

退出码: 有违规为 1，否则为 0。
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
SCOPE = BACKEND / "app"
SCOPE_REL = SCOPE.relative_to(REPO).as_posix()

# "name:" / "name (type):" / "*args:" / "**kwargs:" 这四种 Args 段条目写法
ARG_ENTRY = re.compile(r"(\*{0,2}\w+)\s*(?:\(|:)")
# git diff 的 hunk 头：@@ -旧起点,旧行数 +新起点,新行数 @@
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
# 装饰器名出现在这些位置上，视为路由处理函数
ROUTE_METHODS = frozenset(
    {
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
        "api_route",
        "websocket",
    }
)

RULES: dict[str, str] = {
    "R1": "公开函数缺 docstring",
    "R3": "有参数的公开函数缺 Args: 段",
    "R4": "Args: 段漏列参数",
    "R5": "有返回值的公开函数缺返回值标注",
    "R7": "Args: 段列了签名中不存在的名字",
}


class Finding(NamedTuple):
    """一条违规：所在行区间与规则编号。"""

    lineno: int
    end_lineno: int
    code: str


def _git(*args: str) -> str:
    """执行只读 git 命令，失败时返回空串（不是仓库也能跑全量模式）。

    Args:
        *args: 传给 git 的参数。

    Returns:
        str: 标准输出；命令失败时为空串。
    """
    result = subprocess.run(
        ["git", *args],
        cwd=REPO,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return result.stdout if result.returncode == 0 else ""


def changed_ranges() -> dict[str, list[tuple[int, int]]]:
    """取本次改动在「新文件一侧」覆盖的行区间。

    未跟踪的新文件整份都算改动，否则新建文件永远不会被检查。

    Returns:
        dict[str, list[tuple[int, int]]]: 仓库相对路径 → 行区间列表。
    """
    ranges: dict[str, list[tuple[int, int]]] = {}
    current = ""
    for line in _git("diff", "-U0", "HEAD", "--", SCOPE_REL).splitlines():
        if line.startswith("+++ b/"):
            current = line[len("+++ b/") :]
            ranges.setdefault(current, [])
        elif current and line.startswith("@@"):
            match = HUNK.match(line)
            if match is None:
                continue
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            if count:
                ranges[current].append((start, start + count - 1))

    for line in _git(
        "ls-files", "--others", "--exclude-standard", "--", SCOPE_REL
    ).splitlines():
        if line.endswith(".py"):
            ranges[line] = [(1, sys.maxsize)]
    return ranges


def resolve_targets(raw: list[str], scan_all: bool) -> tuple[list[Path], bool]:
    """确定要检查哪些文件，以及是否整文件检查。

    Args:
        raw: 命令行传入的路径，可以是文件或目录。
        scan_all: 为 True 时忽略 raw，扫描整个 backend/app。

    Returns:
        tuple[list[Path], bool]: 待检查文件（已去重排序）与「是否整文件检查」标志。
    """
    if scan_all or raw:
        candidates: list[Path] = []
        for item in raw or [str(SCOPE)]:
            path = Path(item)
            candidates.extend(path.rglob("*.py") if path.is_dir() else [path])
        files = sorted({f for f in candidates if f.suffix == ".py" and f.is_file()})
        return files, True

    files = sorted(REPO / key for key in changed_ranges() if (REPO / key).is_file())
    return files, False


def documented_params(doc: str) -> list[str]:
    """取出 docstring 里 ``Args:`` 段列出的参数名。

    Args:
        doc: 函数的 docstring 原文。

    Returns:
        list[str]: 参数名，已去掉 ``*`` / ``**`` 前缀；没有 Args 段时为空列表。
    """
    names: list[str] = []
    inside = False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped.startswith("Args:"):
            inside = True
            continue
        if not inside:
            continue
        if not stripped or not line.startswith((" ", "\t")):
            inside = False
            continue
        match = ARG_ENTRY.match(stripped)
        if match:
            names.append(match.group(1).lstrip("*"))
    return names


def returns_value(node: ast.AST) -> bool:
    """判断函数体里是否存在带值的 ``return``。

    Args:
        node: 函数定义节点。

    Returns:
        bool: 存在 ``return <表达式>`` 时为 True。
    """
    return any(
        isinstance(child, ast.Return) and child.value is not None
        for child in ast.walk(node)
    )


def signature_params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """取出签名里的全部参数名，含 ``*args`` / ``**kwargs``，不含 self 与 cls。

    Args:
        node: 函数定义节点。

    Returns:
        list[str]: 参数名列表。
    """
    names = [
        a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
    ]
    if node.args.vararg:
        names.append(node.args.vararg.arg)
    if node.args.kwarg:
        names.append(node.args.kwarg.arg)
    return [name for name in names if name not in ("self", "cls")]


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """判断函数是否只是 ``@overload`` 的类型声明桩。

    Args:
        node: 函数定义节点。

    Returns:
        bool: 被 ``@overload`` 装饰时为 True。
    """
    return any(
        isinstance(item, ast.Name) and item.id == "overload"
        for item in node.decorator_list
    )


def public_functions(
    tree: ast.Module,
) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """只产出模块级函数与类方法。

    函数体内嵌套定义的 ``wrapper`` / ``inner`` 属于实现细节，由外层函数的 docstring 覆盖；
    ``@overload`` 桩没有函数体，docstring 写在真正的实现上。

    Args:
        tree: 模块的 AST。

    Returns:
        Iterator[FunctionDef | AsyncFunctionDef]: 依次产出的函数定义节点。
    """
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            candidates = node.body
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates = [node]
        else:
            continue
        for item in candidates:
            if isinstance(
                item, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not _is_overload(item):
                yield item


def is_route_handler(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """判断函数是否被 ``.get`` / ``.post`` 一类装饰器注册为路由。

    Args:
        node: 函数定义节点。

    Returns:
        bool: 任一装饰器是路由注册调用时为 True。
    """
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr in ROUTE_METHODS:
            return True
    return False


def check_file(path: Path) -> list[Finding]:
    """按五条规则检查单个文件。

    Args:
        path: 待检查的 Python 文件。

    Returns:
        list[Finding]: 违规列表；文件无法解析时为空。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return []

    findings: list[Finding] = []
    for node in public_functions(tree):
        doc = ast.get_docstring(node) or ""
        public = not node.name.startswith("_")
        params = signature_params(node)
        listed = documented_params(doc)

        def add(code: str) -> None:
            findings.append(Finding(node.lineno, node.end_lineno or node.lineno, code))

        if public and not doc:
            add("R1")
        if (
            public
            and doc
            and params
            and "Args:" not in doc
            and not is_route_handler(node)
        ):
            add("R3")
        if listed:
            if any(param not in listed for param in params):
                add("R4")
            if any(name not in params for name in listed):
                add("R7")
        if public and node.returns is None and returns_value(node):
            add("R5")
    return findings


def intersects(finding: Finding, spans: list[tuple[int, int]]) -> bool:
    """判断违规所属函数是否与本次改动的行区间有交集。

    Args:
        finding: 一条违规，带着整个函数的行区间。
        spans: 该文件本次改动覆盖的行区间。

    Returns:
        bool: 有交集时为 True。
    """
    return any(
        finding.lineno <= end and start <= finding.end_lineno for start, end in spans
    )


def main() -> int:
    """解析命令行、跑检查并打印结果。

    Returns:
        int: 进程退出码，有违规时为 1。
    """
    parser = argparse.ArgumentParser(description="docstring 与返回值标注闸门")
    parser.add_argument(
        "paths", nargs="*", help="指定文件或目录（整文件检查）；留空则只看本次改动"
    )
    parser.add_argument(
        "--all", action="store_true", dest="scan_all", help="扫描整个 backend/app"
    )
    args = parser.parse_args()

    targets, whole_file = resolve_targets(args.paths, args.scan_all)
    if not targets:
        print("没有需要检查的文件。")
        return 0

    ranges = {} if whole_file else changed_ranges()
    total = 0
    for path in targets:
        key = path.relative_to(REPO).as_posix()
        spans = ranges.get(key, [])
        for finding in check_file(path):
            # R5 是全局硬规则：不管改没改这行，缺标注就要报
            if (
                not whole_file
                and finding.code != "R5"
                and not intersects(finding, spans)
            ):
                continue
            total += 1
            print(f"{key}:{finding.lineno}: {finding.code} {RULES[finding.code]}")

    if total:
        print(
            f"\n共 {total} 处违规（{len(targets)} 个文件）。规则说明见 docs/standards/01-后端-命名与代码格式.md。"
        )
        return 1
    print(f"通过：{len(targets)} 个文件无违规。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
