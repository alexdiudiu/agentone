"""Data API scope: directory boundary, traversal, prefix listing."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import workload_token as wt
from agentone.api import Handler


def principal(agent="agent-1"):
    payload = wt.verify("k", wt.issue("k", "tenant", agent, "job"))
    return {"kind": "workload", "tenant": "tenant", "agent": agent,
            "prefixes": payload["p"], "resources": payload["r"],
            "payload": payload}


def scope(resource, raw, list_mode=False):
    h = object.__new__(Handler)
    return h._scope(principal(), resource, raw, list_mode=list_mode)


def test_similar_prefix_and_escape_are_rejected():
    assert scope("files", "agents/agent-1/x") == "agents/agent-1/x"
    assert scope("files", "agents/agent-1/sub/x") == "agents/agent-1/sub/x"
    assert scope("files", "agents/agent-1-other/x") is None
    assert scope("files", "agents/agent-10/x") is None
    assert scope("files", "agents/agent-1/../agent-2/x") is None
    assert scope("files", "agents/agent-1/%2e%2e/agent-2/x") is None
    assert scope("files", "agents/agent-1//x") is None
    assert scope("files", "/etc/passwd") is None


def test_object_keys_and_list_prefix_boundary():
    assert scope("objects", "agents/agent-1/x") == "agents/agent-1/x"
    assert scope("objects", "agents/agent-1/../agent-2/x") is None
    assert scope("objects", "agents/agent-10/x") is None
    assert scope("objects", "", list_mode=True) == "agents/agent-1/"
    assert scope("objects", "agents/agent-1", list_mode=True) == "agents/agent-1/"
    assert scope("objects", "agents/agent-10", list_mode=True) is None


def test_user_principal_keeps_full_tenant_scope():
    h = object.__new__(Handler)
    user = {"kind": "user", "tenant": "tenant", "user": {"id": "tenant"}}
    assert h._scope(user, "files", "any/dir/file") == "any/dir/file"
