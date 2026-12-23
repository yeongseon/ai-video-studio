"""Tests for production_checks module."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from creator_service.production_checks import (
    ProductionConfigError,
    validate_production_config,
)


def _prod_env(**overrides: str) -> dict[str, str]:
    """Return a minimal valid production environment, with optional overrides."""
    base = {
        "ENVIRONMENT": "production",
        "DATABASE_URL": "postgresql://user:strong-random-password@db:5432/mydb",
        "CORS_ORIGINS": "https://studio.example.com",
        "REDIS_URL": "redis://redis:6379/0",
        "ARTIFACT_ROOT": "/mnt/data/artifacts",
        "ADMIN_API_KEY": "a-secure-admin-key-at-least-16",
    }
    base.update(overrides)
    return base


class TestDevelopmentMode:
    """In development mode, no checks should run."""

    def test_no_env_set(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            validate_production_config()

    def test_explicit_development(self) -> None:
        with patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=True):
            validate_production_config()


class TestStagingMode:
    """Staging should run the same checks as production."""

    def test_staging_runs_checks_with_valid_config(self) -> None:
        env = _prod_env(ENVIRONMENT="staging")
        with patch.dict(os.environ, env, clear=True):
            validate_production_config()

    def test_staging_allows_missing_api_key(self) -> None:
        with patch.dict(os.environ, _prod_env(ENVIRONMENT="staging"), clear=True):
            validate_production_config()

    def test_staging_rejects_weak_database_password(self) -> None:
        with (
            patch.dict(
                os.environ,
                _prod_env(
                    ENVIRONMENT="staging",
                    DATABASE_URL="postgresql://user:password@db:5432/mydb",
                ),
                clear=True,
            ),
            pytest.raises(ProductionConfigError, match="DATABASE_URL"),
        ):
            validate_production_config()


class TestProductionMode:
    """In production mode, missing/unsafe config must fail."""

    def test_valid_config_passes(self) -> None:
        with patch.dict(os.environ, _prod_env(), clear=True):
            validate_production_config()

    def test_missing_admin_api_key_fails_in_production(self) -> None:
        env = _prod_env()
        del env["ADMIN_API_KEY"]
        with (
            patch.dict(os.environ, env, clear=True),
            pytest.raises(ProductionConfigError, match="ADMIN_API_KEY"),
        ):
            validate_production_config()

    def test_database_url_with_default_password(self) -> None:
        with (
            patch.dict(
                os.environ,
                _prod_env(DATABASE_URL="postgresql://user:password@db:5432/mydb"),
                clear=True,
            ),
            pytest.raises(ProductionConfigError, match="DATABASE_URL"),
        ):
            validate_production_config()

    def test_database_url_with_empty_password(self) -> None:
        with (
            patch.dict(
                os.environ,
                _prod_env(DATABASE_URL="postgresql://user:@db:5432/mydb"),
                clear=True,
            ),
            pytest.raises(ProductionConfigError, match="DATABASE_URL"),
        ):
            validate_production_config()

    def test_missing_database_url(self) -> None:
        with (
            patch.dict(os.environ, _prod_env(DATABASE_URL=""), clear=True),
            pytest.raises(ProductionConfigError, match="DATABASE_URL"),
        ):
            validate_production_config()

    def test_database_url_with_strong_password_passes(self) -> None:
        with patch.dict(
            os.environ,
            _prod_env(DATABASE_URL="postgresql://user:x9Kf2mPqR7vL@db:5432/mydb"),
            clear=True,
        ):
            validate_production_config()

    def test_missing_cors_origins(self) -> None:
        with (
            patch.dict(os.environ, _prod_env(CORS_ORIGINS=""), clear=True),
            pytest.raises(ProductionConfigError, match="CORS_ORIGINS"),
        ):
            validate_production_config()

    def test_wildcard_cors_origins(self) -> None:
        with (
            patch.dict(os.environ, _prod_env(CORS_ORIGINS="*"), clear=True),
            pytest.raises(ProductionConfigError, match="wildcard"),
        ):
            validate_production_config()

    def test_missing_redis_url(self) -> None:
        with (
            patch.dict(os.environ, _prod_env(REDIS_URL=""), clear=True),
            pytest.raises(ProductionConfigError, match="REDIS_URL"),
        ):
            validate_production_config()

    def test_multiple_errors_reported(self) -> None:
        with (
            patch.dict(
                os.environ,
                _prod_env(DATABASE_URL=""),
                clear=True,
            ),
            pytest.raises(ProductionConfigError) as exc_info,
        ):
            validate_production_config()
        msg = str(exc_info.value)
        assert "DATABASE_URL" in msg

    def test_relative_artifact_root_warns(self) -> None:
        """Relative ARTIFACT_ROOT is a warning, not an error."""
        with patch.dict(os.environ, _prod_env(ARTIFACT_ROOT="./data/artifacts"), clear=True):
            validate_production_config()


class TestWorkerJobFloors:
    """A malformed free-space floor stops the Worker at boot, in every environment (#1043)."""

    @pytest.mark.parametrize("environment", ["development", "staging", "production"])
    @pytest.mark.parametrize("name", [
        "MEDIA_ARTIFACT_DISK_LOW_WATERMARK_BYTES", "MEDIA_TEMP_DISK_LOW_WATERMARK_BYTES",
    ])
    def test_worker_refuses_to_start(self, environment: str, name: str) -> None:
        env = _prod_env(ENVIRONMENT=environment, **{name: "2GiB"})
        with patch.dict(os.environ, env, clear=True), pytest.raises(ProductionConfigError, match=name):
            validate_production_config(service_kind="worker")

    def test_valid_and_disabled_floors_start(self) -> None:
        env = {"MEDIA_ARTIFACT_DISK_LOW_WATERMARK_BYTES": "2147483648", "MEDIA_TEMP_DISK_LOW_WATERMARK_BYTES": "-1"}
        with patch.dict(os.environ, env, clear=True):
            validate_production_config(service_kind="worker")

    def test_api_does_not_depend_on_the_worker_floors(self) -> None:
        with patch.dict(os.environ, {"MEDIA_ARTIFACT_DISK_LOW_WATERMARK_BYTES": "2GiB"}, clear=True):
            validate_production_config(service_kind="api")
