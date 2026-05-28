"""
tests/unit/test_config_loader.py
==================================
Tests for YAML config loading, env-var substitution, and validation.
"""

import os
import pytest
import yaml
from pathlib import Path

from src.utils.config_loader import load_config, _substitute_env
from src.exceptions import ConfigurationError


class TestEnvSubstitution:

    def test_substitutes_env_var(self, monkeypatch):
        monkeypatch.setenv("MY_HOST", "https://example.com")
        result = _substitute_env("${MY_HOST}")
        assert result == "https://example.com"

    def test_keeps_placeholder_if_var_missing(self):
        result = _substitute_env("${UNSET_VAR_XYZ_123}")
        assert result == "${UNSET_VAR_XYZ_123}"

    def test_nested_dict_substitution(self, monkeypatch):
        monkeypatch.setenv("TOKEN", "abc123")
        result = _substitute_env({"credentials": {"token": "${TOKEN}"}})
        assert result["credentials"]["token"] == "abc123"

    def test_list_substitution(self, monkeypatch):
        monkeypatch.setenv("CAT1", "main")
        result = _substitute_env(["${CAT1}", "fixed"])
        assert result == ["main", "fixed"]

    def test_non_string_passthrough(self):
        assert _substitute_env(42) == 42
        assert _substitute_env(True) is True
        assert _substitute_env(None) is None


class TestLoadConfig:

    def _write_yaml(self, tmp_path: Path, content: dict) -> str:
        p = tmp_path / "test_config.yaml"
        p.write_text(yaml.dump(content))
        return str(p)

    def _minimal_config(self) -> dict:
        return {
            "migration_id": "test-001",
            "source": {
                "name": "src",
                "cloud": "aws",
                "credentials": {"host": "https://src.example.com", "token": "tok-src"},
            },
            "target": {
                "name": "tgt",
                "cloud": "azure",
                "credentials": {"host": "https://tgt.example.com", "token": "tok-tgt"},
            },
        }

    def test_loads_valid_config(self, tmp_path):
        path = self._write_yaml(tmp_path, self._minimal_config())
        config = load_config(path)
        assert config.migration_id == "test-001"
        assert config.source.cloud.value == "aws"
        assert config.target.cloud.value == "azure"

    def test_raises_on_missing_file(self):
        with pytest.raises(ConfigurationError, match="not found"):
            load_config("/nonexistent/path/config.yaml")

    def test_raises_on_invalid_yaml(self, tmp_path):
        p = tmp_path / "bad.yaml"
        p.write_text("key: [unclosed bracket")
        with pytest.raises(ConfigurationError, match="YAML parse error"):
            load_config(str(p))

    def test_overrides_applied(self, tmp_path):
        path = self._write_yaml(tmp_path, self._minimal_config())
        config = load_config(path, overrides={"dry_run": True})
        assert config.dry_run is True

    def test_env_substitution_in_yaml(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TEST_HOST", "https://env-host.example.com")
        data = self._minimal_config()
        data["source"]["credentials"]["host"] = "${TEST_HOST}"
        path = self._write_yaml(tmp_path, data)
        config = load_config(path)
        assert config.source.credentials.host == "https://env-host.example.com"

    def test_default_mode_is_full(self, tmp_path):
        path = self._write_yaml(tmp_path, self._minimal_config())
        config = load_config(path)
        assert config.mode.value == "full"

    def test_node_type_map_loaded(self, tmp_path):
        data = self._minimal_config()
        data["node_type_map"] = {"m5.xlarge": "Standard_D4s_v3"}
        path = self._write_yaml(tmp_path, data)
        config = load_config(path)
        assert config.node_type_map["m5.xlarge"] == "Standard_D4s_v3"
