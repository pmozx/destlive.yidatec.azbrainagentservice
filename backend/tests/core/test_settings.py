"""配置校验的回归测试（报告 P0-6 与驱动映射收敛）。

三件事都关乎「启动前就该失败」：数据库口令留空、非 sqlite 场景必须报错；
驱动映射只允许存在一份事实源（``DatabaseTypeEnum``），否则各处拼接 URL 会漂移。
"""

import pytest
from pydantic import ValidationError

from app.common.enums import DatabaseTypeEnum
from app.config.setting import Settings


def test_empty_database_password_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """口令留空且不是 sqlite：启动期就报错，而不是等到第一次建连。"""
    monkeypatch.setenv("DATABASE_TYPE", DatabaseTypeEnum.POSTGRES.value)
    monkeypatch.setenv("DATABASE_PASSWORD", "")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "DATABASE_PASSWORD" in str(excinfo.value)


def test_empty_password_allowed_for_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    """sqlite 不需要口令，不能被同一条校验误伤。"""
    monkeypatch.setenv("DATABASE_TYPE", DatabaseTypeEnum.SQLITE.value)
    monkeypatch.setenv("DATABASE_PASSWORD", "")

    assert Settings().DATABASE_PASSWORD == ""


def test_driver_mapping_has_single_source() -> None:
    """驱动映射只留 enums 一份：三种类型的取值与历史 URL 口径一致，未知值回落 postgres。"""
    assert DatabaseTypeEnum.async_driver_for("postgres") == "postgresql+asyncpg"
    assert DatabaseTypeEnum.async_driver_for("mysql") == "mysql+aiomysql"
    assert DatabaseTypeEnum.async_driver_for("sqlite") == "sqlite+aiosqlite"
    assert DatabaseTypeEnum.async_driver_for("oracle") == "postgresql+asyncpg"


def test_mineru_enabled_requires_private_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """启用 MinerU 时地址留空就在启动期失败，不再回落公网默认地址。"""
    monkeypatch.setenv("MINERU_ENABLE", "true")
    monkeypatch.setenv("MINERU_BASE_URL", "")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "false")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "MINERU_BASE_URL" in str(excinfo.value)


def test_mineru_rejects_public_saas_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """MinerU 主路径只允许私有化部署地址，mineru.net 公网 SaaS 直接拒绝。"""
    monkeypatch.setenv("MINERU_ENABLE", "true")
    monkeypatch.setenv("MINERU_BASE_URL", "https://mineru.net/api")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "false")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "mineru.net" in str(excinfo.value)


def test_mineru_disabled_allows_empty_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭 MinerU 时允许地址留空，不影响不启用解析的部署形态。"""
    monkeypatch.setenv("MINERU_ENABLE", "false")
    monkeypatch.setenv("MINERU_BASE_URL", "")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "false")

    assert Settings().MINERU_ENABLE is False


def test_mineru_fallback_disabled_by_default_allows_empty_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公网兜底默认关闭时允许 token 留空，不会误触发公网解析。"""
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "false")
    monkeypatch.setenv("MINERU_FALLBACK_API_TOKEN", "")

    assert Settings().MINERU_FALLBACK_ENABLE is False


def test_mineru_fallback_enabled_requires_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式开启公网兜底必须注入 token，否则启动期直接失败。"""
    monkeypatch.setenv("MINERU_ENABLE", "true")
    monkeypatch.setenv("MINERU_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "true")
    monkeypatch.setenv("MINERU_FALLBACK_API_TOKEN", "")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "MINERU_FALLBACK_API_TOKEN" in str(excinfo.value)


def test_mineru_fallback_rejects_non_mineru_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """公网兜底地址只允许 mineru.net，避免把 token 发给第三方域名。"""
    monkeypatch.setenv("MINERU_ENABLE", "true")
    monkeypatch.setenv("MINERU_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "true")
    monkeypatch.setenv("MINERU_FALLBACK_API_TOKEN", "test-token")
    monkeypatch.setenv("MINERU_FALLBACK_BASE_URL", "https://evil.example.com/api/v4")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "MINERU_FALLBACK_BASE_URL" in str(excinfo.value)
    assert "mineru.net" in str(excinfo.value)


def test_mineru_fallback_accepts_explicit_mineru_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式配置 mineru.net 与 token 时校验通过。"""
    monkeypatch.setenv("MINERU_ENABLE", "true")
    monkeypatch.setenv("MINERU_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("MINERU_FALLBACK_ENABLE", "true")
    monkeypatch.setenv("MINERU_FALLBACK_BASE_URL", "https://mineru.net/api/v4")
    monkeypatch.setenv("MINERU_FALLBACK_API_TOKEN", "test-token")
    monkeypatch.setenv("MINERU_FALLBACK_MODEL", "vlm")
    monkeypatch.setenv("MINERU_FALLBACK_TIMEOUT", "600")
    monkeypatch.setenv("MINERU_FALLBACK_MAX_CONCURRENCY", "1")

    config = Settings()

    assert config.MINERU_FALLBACK_ENABLE is True
    assert config.MINERU_FALLBACK_BASE_URL == "https://mineru.net/api/v4"
    assert config.MINERU_FALLBACK_API_TOKEN == "test-token"
    assert config.MINERU_FALLBACK_MODEL == "vlm"
