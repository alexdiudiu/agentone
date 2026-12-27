"""Runtime limit registry and configured default behavior (no database)."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from agentone import config, limits


class FakeCon:
    def __init__(self, platform, tenant):
        self.platform = platform
        self.tenant = tenant

    def run(self, sql, **params):
        if "FROM platform_limits" in sql:
            return list(self.platform.items())
        if "FROM tenant_limits" in sql:
            return list(self.tenant.items())
        return []


class FakeLedger:
    def __init__(self, platform=None, tenant=None):
        self.platform = platform or {}
        self.tenant = tenant or {}

    @contextmanager
    def _tx(self, privileged=False, tenant=None):
        yield FakeCon(self.platform, self.tenant)


def test_limit_defaults_are_commercial_and_new_caps_are_raised():
    assert config.INPUT_MAX_BYTES >= 65536
    assert config.MODEL_MAX_TOKENS >= 8192
    assert config.MODEL_REQUEST_MAX_BYTES >= 2 * 1024 * 1024
    assert config.MODEL_TEXT_MAX_CHARS >= 128000
    assert config.GUEST_WRITE_FILE_MAX_BYTES >= 1024 * 1024
    assert config.GUEST_READ_FILE_MAX_CHARS >= 65536
    assert config.WORKSPACE_FILE_MAX_BYTES >= 8 * 1024 * 1024
    assert limits.LIMIT_SPECS["skill_bindings_max"].default >= 100
    assert limits.LIMIT_SPECS["mcp_servers_max"].default >= 10
    assert limits.LIMIT_SPECS["knowledge_bases_max"].default >= 50
    assert limits.LIMIT_SPECS["knowledge_chunk_max"].default >= 500


def test_effective_limit_precedence_tenant_over_platform_over_default():
    ledger = FakeLedger(
        platform={"input_max_bytes": 131072, "model_max_tokens": 4096},
        tenant={"input_max_bytes": 262144})
    values = limits.resolve(ledger, tenant_id="t1", keys=[
        "input_max_bytes", "model_max_tokens", "guest_write_file_max_bytes"])
    assert values["input_max_bytes"] == 262144
    assert values["model_max_tokens"] == 4096
    assert values["guest_write_file_max_bytes"] == limits.LIMIT_SPECS[
        "guest_write_file_max_bytes"].default


def test_platform_and_tenant_views_expose_override_state_and_bounds():
    ledger = FakeLedger(
        platform={"input_max_bytes": 131072},
        tenant={"input_max_bytes": 262144})
    platform = {i["key"]: i for i in limits.platform_view(ledger)["items"]}
    tenant = {i["key"]: i for i in limits.tenant_view(ledger, "t1")["items"]}
    assert platform["input_max_bytes"]["limit"] == 131072
    assert platform["input_max_bytes"]["override"] is True
    assert tenant["input_max_bytes"]["limit"] == 262144
    assert tenant["input_max_bytes"]["platform_limit"] == 131072
    assert tenant["input_max_bytes"]["default"] == 65536
    assert tenant["input_max_bytes"]["min"] <= tenant["input_max_bytes"]["limit"] <= tenant["input_max_bytes"]["max"]


def test_limit_update_validation_rejects_unknown_keys_and_out_of_range():
    with pytest.raises(ValueError):
        limits._clean_updates({"unknown-limit": 1})
    with pytest.raises(ValueError):
        limits._clean_updates({"input_max_bytes": 10})
    with pytest.raises(ValueError):
        limits._clean_updates({})
    assert limits._clean_updates({"input_max_bytes": None}) == {"input_max_bytes": None}


def test_resolve_falls_back_when_ledger_lacks_limit_tables():
    class Broken:
        @contextmanager
        def _tx(self):
            raise RuntimeError("no schema")
    values = limits.resolve(Broken(), keys=["input_max_bytes"])
    assert values["input_max_bytes"] == config.INPUT_MAX_BYTES
