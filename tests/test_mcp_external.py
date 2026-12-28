"""External MCP client safety and protocol parsing (no network)."""

from unittest import mock

import pytest

from agentone import config, mcp_external


def test_url_scheme_and_credentials_are_rejected():
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external.validate_url("ftp://example.com/mcp")
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external.validate_url("https://user:pass@example.com/mcp")
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external.validate_url("")


def test_private_addresses_are_blocked_unless_allowlisted():
    with mock.patch.object(config, "MCP_EGRESS_ALLOW", ()):
        with pytest.raises(mcp_external.MCPExternalError):
            mcp_external.validate_url("http://127.0.0.1:8080/mcp")
        with pytest.raises(mcp_external.MCPExternalError):
            mcp_external.validate_url("http://10.0.0.5/mcp")
    with mock.patch.object(config, "MCP_EGRESS_ALLOW",
                           ("127.0.0.1:8080",)):
        assert mcp_external.validate_url("http://127.0.0.1:8080/mcp")


def test_sse_and_json_responses_are_parsed():
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    import json
    raw = ("event: message\n"
           "data: " + json.dumps(payload) + "\n\n").encode()
    assert mcp_external._decode_response(raw, "text/event-stream") == payload
    assert mcp_external._decode_response(json.dumps(payload).encode(),
                                        "application/json") == payload
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external._decode_response(b"not json", "application/json")


def test_error_results_raise():
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external._result(
            {"jsonrpc": "2.0", "id": 1,
             "error": {"code": -32601, "message": "nope"}}, 1)
    assert mcp_external._result(
        {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}, 1) == {"tools": []}


def test_runtime_context_mcp_contracts_follow_bindings(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from agentone import capabilities, mcp_projection, mcp_server

    store = capabilities.CapabilityStore(SimpleNamespace(_tx=lambda: nullcontext(None)))
    catalog = [{"name": "read", "description": "Read a metric",
                "input_schema": {"type": "object", "required": ["key"]}},
               {"name": "unbound"}]
    monkeypatch.setattr(store, "_mcp_row", lambda con, owner, server_id: {
        "id": server_id, "name": "ops", "state": "ACTIVE", "tools": catalog,
        "transport": "http"})
    checked = []
    monkeypatch.setattr(mcp_projection, "validate",
                        lambda con, owner, row, binding: checked.append(binding))
    binding = {"server_id": "ops-id", "name": "ops", "tools": ["read"]}
    caps = {"mcp_external": [binding], "mcp": {"tools": ["workspace_rules"]}}
    monkeypatch.setattr(capabilities.config, "MCP_EXTERNAL_ENABLED", True)
    ctx = store.runtime_context("owner", caps)
    assert checked == [binding]
    assert ctx["mcp_external"] == [{"id": "ops-id", "name": "ops",
                                    "tools": [catalog[0]]}]
    assert ctx["mcp"]["tool_specs"] == [{
        "name": "workspace_rules",
        "description": mcp_server.TOOLS["workspace_rules"]["description"],
        "input_schema": mcp_server.TOOLS["workspace_rules"]["inputSchema"],
    }]
    assert "tool_specs" not in caps["mcp"]
    monkeypatch.setattr(capabilities.config, "MCP_EXTERNAL_ENABLED", False)
    assert store.runtime_context("owner", caps)["mcp_external"] == []
