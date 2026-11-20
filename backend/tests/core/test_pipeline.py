"""流水线的落库前校验回归。

``pipeline.validate_embedding`` 是向量写入前的唯一强校验口径：维度不符必须在落库前拒绝，
否则错误会延后到 PostgreSQL 的 ``vector`` 列上，表现为「写入成功但检索不到」这类隐性故障。
"""

import pytest

from app.config.setting import settings
from app.core.exceptions import CustomException
from app.core.rag.pipeline import validate_embedding


def test_validate_embedding_returns_floats() -> None:
    """维度正确时统一转 float（调用方可能传 Decimal / int 数组）。"""
    result = validate_embedding([0] * settings.VECTOR_DIM)
    assert len(result) == settings.VECTOR_DIM
    assert all(isinstance(value, float) for value in result)


def test_validate_embedding_rejects_wrong_dimension() -> None:
    """维度不符抛 400，并且错误信息里带上期望值与实际值，便于定位模型配置问题。"""
    with pytest.raises(CustomException) as excinfo:
        validate_embedding([0.1] * (settings.VECTOR_DIM - 1))
    assert excinfo.value.status_code == 400
    assert str(settings.VECTOR_DIM) in excinfo.value.msg
    assert str(settings.VECTOR_DIM - 1) in excinfo.value.msg
