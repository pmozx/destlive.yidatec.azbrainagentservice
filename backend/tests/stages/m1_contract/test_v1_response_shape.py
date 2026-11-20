"""`/v1` 契约端点的响应形状快照。

C6 把 21 条端点的出参从「`dict[str, Any]` 拼装」改成「构造已声明的响应模型」，
对外形状必须逐字不变。这条快照守两件事：

1. **每条端点的成功响应引用哪个模型**（`200` / `201` / `202` 受理回执）；
2. **这些模型连同嵌套引用的字段集合与类型**。

刻意不纳入快照：`summary` / `tags` / `description`（编档措辞，与形状无关）、
错误响应（``tests/stages/m1_contract/test_skeleton.py`` 已守 ``ContractErrorResponse`` 引用）、
``/v1/test/*``（开发期辅助路由，不属于契约接口）。

确实要改契约时，人工核对 diff 后重新生成（在 ``backend/`` 目录下执行）：

    PYTHONPATH=. python tests/stages/m1_contract/test_v1_response_shape.py --write
"""

import json
import sys
from pathlib import Path
from typing import Any

from app import create_app

SNAPSHOT = Path(__file__).with_name("v1_response_shape.json")
V1_PREFIX = "/v1"
TEST_PREFIX = "/v1/test/"
SUCCESS_CODES = ("200", "201", "202")


def _type_repr(schema: dict[str, Any]) -> str:
    """把一个 JSON schema 压成一行可读文本，只留形状相关字段。

    Args:
        schema: OpenAPI 里的一段 schema；可能是 ``$ref``、``anyOf``、数组或标量。

    Returns:
        str: 稳定可比的单行描述；``dict[str, Any]`` 与具名模型因此可以区分开。
    """
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema:
        return "anyOf=" + "|".join(_type_repr(item) for item in schema["anyOf"])
    if "allOf" in schema:
        return "allOf=" + "|".join(_type_repr(item) for item in schema["allOf"])
    parts: list[str] = []
    for key in ("type", "format", "minimum", "maximum", "minLength", "maxLength"):
        if key in schema:
            parts.append(f"{key}={schema[key]}")
    if "items" in schema:
        parts.append("items=" + _type_repr(schema["items"]))
    if "additionalProperties" in schema:
        extra = schema["additionalProperties"]
        parts.append(
            "additionalProperties=" + ("true" if extra is True else _type_repr(extra))
        )
    return ",".join(parts)


def _collect_refs(node: Any) -> set[str]:
    """递归收集一段 schema 里出现过的模型名。

    Args:
        node: 任意 JSON 片段；只在 ``$ref`` 处取值，其余位置继续下钻。

    Returns:
        set[str]: ``#/components/schemas/<名字>`` 里的名字集合。
    """
    found: set[str] = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            found.add(ref.rsplit("/", 1)[-1])
        for value in node.values():
            found |= _collect_refs(value)
    elif isinstance(node, list):
        for item in node:
            found |= _collect_refs(item)
    return found


def project(spec: dict[str, Any]) -> dict[str, Any]:
    """把 OpenAPI 规格投影成快照结构：端点表 + 可达的响应模型形状。

    Args:
        spec: ``create_app().openapi()`` 的完整规格。

    Returns:
        dict[str, Any]: ``endpoints`` 按路径与方法排序，``schemas`` 只装端点能走到的模型。
    """
    schemas: dict[str, Any] = spec.get("components", {}).get("schemas", {})
    endpoints: list[dict[str, Any]] = []
    reachable: set[str] = set()

    for path, methods in sorted(spec["paths"].items()):
        if not path.startswith(V1_PREFIX) or path.startswith(TEST_PREFIX):
            continue
        for method, operation in sorted(methods.items()):
            success: dict[str, str] = {}
            for code in SUCCESS_CODES:
                body = _responses_schema(operation, code)
                if body is None:
                    continue
                success[code] = _type_repr(body)
                reachable |= _collect_refs(body)
            endpoints.append(
                {"method": method.upper(), "path": path, "responses": success}
            )

    # 传递闭包：嵌套模型（引用列表、anyOf 分支）也要进快照，否则换个字段类型查不出来
    pending = sorted(reachable)
    while pending:
        for ref in _collect_refs(schemas.get(pending.pop(), {})):
            if ref not in reachable:
                reachable.add(ref)
                pending.append(ref)

    shapes = {
        name: {
            "required": sorted(schemas[name].get("required", ())),
            "properties": {
                field: _type_repr(value)
                for field, value in sorted(schemas[name].get("properties", {}).items())
            },
        }
        for name in sorted(reachable)
        if name in schemas
    }
    return {"endpoints": endpoints, "schemas": shapes}


def _responses_schema(operation: dict[str, Any], code: str) -> dict[str, Any] | None:
    """取一条响应里的 JSON schema；该状态码没有正文时返回 ``None``。

    Args:
        operation: 单个端点的 OpenAPI 操作对象。
        code: HTTP 状态码字符串。
    """
    content = operation.get("responses", {}).get(code, {}).get("content", {})
    return content.get("application/json", {}).get("schema")


def test_v1_response_shape_matches_snapshot() -> None:
    """21 条 `/v1` 端点的成功响应模型与字段形状与快照一致。"""
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert project(create_app().openapi()) == expected


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("只在需要更新契约快照时使用：--write")
    SNAPSHOT.write_text(
        json.dumps(project(create_app().openapi()), ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    print(f"已写入 {SNAPSHOT}")
