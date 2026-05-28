"""
tests/conftest.py
==================
Shared pytest fixtures available to all test modules.
"""

import os
import pytest


@pytest.fixture(autouse=True)
def _no_real_env_vars(monkeypatch):
    """
    Prevent unit tests from accidentally reading real credentials
    from the developer's .env / shell environment.
    """
    monkeypatch.delenv("SOURCE_DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("SOURCE_DATABRICKS_TOKEN", raising=False)
    monkeypatch.delenv("TARGET_DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("TARGET_DATABRICKS_TOKEN", raising=False)


@pytest.fixture
def fake_source_host():
    return "https://src.azuredatabricks.net"


@pytest.fixture
def fake_target_host():
    return "https://tgt.azuredatabricks.net"
