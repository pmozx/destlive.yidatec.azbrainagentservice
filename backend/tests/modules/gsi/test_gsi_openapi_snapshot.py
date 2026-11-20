"""GSI 只读端点的 OpenAPI 契约快照。

C4 把 6 个「原表直出」资源从手写四件套改成声明式之后，路由必须与改前逐字等价：
路径、方法、summary（前端菜单与联调文档在用）、tag、参数名与约束、响应模型名。

``operationId`` 刻意不进快照——它由端点函数名派生，声明化后必然变化，且无人依赖。
参数 ``description`` 保留：它是 ````Path(description="职级ID", ge=1)`` 里唯一被前端
读到的说明文字。

确实要改契约时，人工核对 diff 后重新生成快照（在 ``backend/`` 目录下执行）：

    PYTHONPATH=. python tests/modules/gsi/test_gsi_openapi_snapshot.py --write
"""

import json
import sys
from pathlib import Path
from typing import Any

from app import create_app

SNAPSHOT = Path(__file__).with_name("gsi_openapi.json")
GSI_PREFIX = "/api/v1/gsi"


def _type_repr(schema: dict[str, Any]) -> str:
    """把参数 / 响应 schema 压成一行可读文本，只留会被人读到或前端依赖的部分。"""
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "allOf" in schema:
        return "|".join(_type_repr(item) for item in schema["allOf"])
    parts: list[str] = []
    for key in ("type", "format", "minimum", "maximum", "minLength", "maxLength"):
        if key in schema:
            parts.append(f"{key}={schema[key]}")
    if "anyOf" in schema:
        parts.append("anyOf=" + "|".join(_type_repr(item) for item in schema["anyOf"]))
    if "items" in schema:
        parts.append("items=" + _type_repr(schema["items"]))
    return ",".join(parts)


def _response_repr(operation: dict[str, Any]) -> str:
    """成功响应的模型名（``200`` 那一条），没有 JSON 正文时留空串。"""
    content = operation.get("responses", {}).get("200", {}).get("content", {})
    schema = content.get("application/json", {}).get("schema", {})
    return _type_repr(schema)


def project(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """把 OpenAPI 规格投影成快照结构：只留 GSI 前缀下的端点。"""
    rows: list[dict[str, Any]] = []
    for path, methods in sorted(spec["paths"].items()):
        if not path.startswith(GSI_PREFIX):
            continue
        for method, operation in sorted(methods.items()):
            rows.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "summary": operation.get("summary", ""),
                    "tags": list(operation.get("tags", ())),
                    "params": [
                        [
                            param["name"],
                            param["in"],
                            bool(param.get("required")),
                            _type_repr(param.get("schema", {})),
                            param.get("description", ""),
                        ]
                        for param in operation.get("parameters", [])
                    ],
                    "response": _response_repr(operation),
                }
            )
    return rows


def test_gsi_openapi_matches_snapshot() -> None:
    """26 个 GSI 只读端点的路径、说明、参数与响应模型与快照一致。"""
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert project(create_app().openapi()) == expected


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("只在需要更新契约快照时使用：--write")
    SNAPSHOT.write_text(
        json.dumps(project(create_app().openapi()), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"已写入 {SNAPSHOT}")
