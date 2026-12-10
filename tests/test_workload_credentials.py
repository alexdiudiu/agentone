
"""Short-lived workload tokens: signature, expiry, and prefix scoping."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import workload_token as wt

KEY = "test-workload-key"


def test_round_trip_is_scoped_to_agent_prefix():
    token = wt.issue(KEY, "tenant-1", "agent-1", "job-1")
    payload = wt.verify(KEY, token)
    assert payload["t"] == "tenant-1"
    assert payload["a"] == "agent-1"
    assert payload["p"] == ["agents/agent-1/"]
    assert wt.allows(payload, "objects", "agents/agent-1/data.json")
    assert wt.allows(payload, "files", "agents/agent-1/notes.txt")
    assert not wt.allows(payload, "objects", "agents/agent-10/data.json")
    assert not wt.allows(payload, "objects", "agents/agent-2/data.json")
    assert not wt.allows(payload, "objects", "")
    assert wt.allows(payload, "objects", "agents/agent-1/sub/deep.json")
    assert wt.allows(payload, "objects", "agents/agent-1")


def test_resource_scope_is_enforced():
    token = wt.issue(KEY, "t", "a", "j", resources=("files",))
    payload = wt.verify(KEY, token)
    assert wt.allows(payload, "files", "agents/a/x")
    assert not wt.allows(payload, "objects", "agents/a/x")


def test_tampering_and_wrong_key_are_rejected():
    token = wt.issue(KEY, "t", "a", "j")
    assert wt.verify("other-key", token) is None
    raw, _, sig = token.rpartition(".")
    assert wt.verify(KEY, raw + "." + ("0" * len(sig))) is None
    assert wt.verify(KEY, "not-a-token") is None


def test_expiry_is_enforced():
    token = wt.issue(KEY, "t", "a", "j", ttl=-1)
    assert wt.verify(KEY, token) is None


def test_token_is_not_the_admin_token():
    token = wt.issue(KEY, "t", "a", "j")
    assert "." in token
    assert not token.startswith("Bearer")


def test_issue_requires_a_key():
    try:
        wt.issue("", "t", "a", "j")
    except ValueError:
        pass
    else:
        raise AssertionError("empty key must be rejected")


def test_similar_prefix_is_not_authorized():
    token = wt.issue(KEY, "t", "agent-1", "j")
    payload = wt.verify(KEY, token)
    assert wt.allows(payload, "objects", "agents/agent-1/x")
    assert not wt.allows(payload, "objects", "agents/agent-10/x")
    assert not wt.allows(payload, "files", "agents/agent-1-other/x")


def test_path_normalization_rejects_traversal():
    for bad in ("agents/a/../b", "agents/a/%2e%2e/b", "agents//a",
                "agents/a/./b", "/agents/a/b/"):
        try:
            wt.normalize_path(bad)
        except ValueError:
            continue
        raise AssertionError("accepted %r" % bad)
    assert wt.normalize_path("/agents/a/b") == "agents/a/b"
    assert wt.normalize_path("", allow_empty=True) == ""


def test_object_keys_reject_traversal():
    for bad in ("agents/a/../b", "agents/a/%2e%2e/b", "/"):
        try:
            wt.normalize_key(bad)
        except ValueError:
            continue
        raise AssertionError("accepted %r" % bad)


def test_credential_is_only_active_while_job_runs():
    payload = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1"))
    assert wt.active(lambda j: {"state": "RUNNING"}, payload)
    assert wt.active(lambda j: {"state": "CLAIMED"}, payload)
    for state in ("SUCCEEDED", "FAILED", "CANCELLED"):
        assert not wt.active(lambda j, s=state: {"state": s}, payload)
    assert not wt.active(lambda j: None, payload)


def test_renewal_extends_the_same_scope():
    first = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1", ttl=60))
    renewed = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1", ttl=600,
                                      prefixes=first["p"],
                                      resources=first["r"]))
    assert renewed["j"] == first["j"]
    assert renewed["p"] == first["p"]
    assert renewed["r"] == first["r"]
    assert renewed["exp"] > first["exp"]

    try:
        wt.issue("", "t", "a", "j")
    except ValueError:
        pass
    else:
        raise AssertionError("empty key must be rejected")


def test_similar_prefix_is_not_authorized():
    token = wt.issue(KEY, "t", "agent-1", "j")
    payload = wt.verify(KEY, token)
    assert wt.allows(payload, "objects", "agents/agent-1/x")
    assert not wt.allows(payload, "objects", "agents/agent-10/x")
    assert not wt.allows(payload, "files", "agents/agent-1-other/x")


def test_path_normalization_rejects_traversal():
    for bad in ("agents/a/../b", "agents/a/%2e%2e/b", "agents//a",
                "agents/a/./b", "/agents/a/b/"):
        try:
            wt.normalize_path(bad)
        except ValueError:
            continue
        raise AssertionError("accepted %r" % bad)
    assert wt.normalize_path("/agents/a/b") == "agents/a/b"
    assert wt.normalize_path("", allow_empty=True) == ""


def test_object_keys_reject_traversal():
    for bad in ("agents/a/../b", "agents/a/%2e%2e/b", "/"):
        try:
            wt.normalize_key(bad)
        except ValueError:
            continue
        raise AssertionError("accepted %r" % bad)


def test_credential_is_only_active_while_job_runs():
    payload = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1"))
    assert wt.active(lambda j: {"state": "RUNNING"}, payload)
    assert wt.active(lambda j: {"state": "CLAIMED"}, payload)
    for state in ("SUCCEEDED", "FAILED", "CANCELLED"):
        assert not wt.active(lambda j, s=state: {"state": s}, payload)
    assert not wt.active(lambda j: None, payload)


def test_renewal_extends_the_same_scope():
    first = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1", ttl=60))
    renewed = wt.verify(KEY, wt.issue(KEY, "t", "a", "job-1", ttl=600,
                                      prefixes=first["p"],
                                      resources=first["r"]))
    assert renewed["j"] == first["j"]
    assert renewed["p"] == first["p"]
    assert renewed["r"] == first["r"]
    assert renewed["exp"] > first["exp"]


def test_issue_requires_a_job():
    try:
        wt.issue(KEY, "t", "a", "")
    except ValueError:
        pass
    else:
        raise AssertionError("empty job id must be rejected")


def test_parent_job_fence_is_bound_to_token():
    token = wt.issue(KEY, "t", "a", "j", fence="7")
    payload = wt.verify(KEY, token)
    assert payload["fence"] == "7"


def test_job_context_rejects_missing_or_stale_fence():
    import pytest
    from agentone.api import Handler
    from agentone.product import ProductError

    class Ledger:
        def get(self, job):
            return {"state": "RUNNING", "fence_token": "2"}

    class Product:
        def turn_by_job(self, job):
            return {"id": "t1", "state": "RUNNING", "owner_id": "o",
                    "session_id": "s", "application_id": None,
                    "end_user_id": None}

        def get_endpoint_session(self, *args):
            return {"id": "s", "state": "ACTIVE", "owner_id": "o",
                    "version_id": "v"}

        def get_version(self, *args):
            return {"id": "v"}

        def apply_service_bindings(self, version, session):
            return dict(version)

    handler = object.__new__(Handler)
    handler.ledger = Ledger()
    handler.product = Product()
    for payload in ({"j": "job"}, {"j": "job", "fence": "1"}):
        with pytest.raises(ProductError):
            Handler._job_context(handler, {"payload": payload})
    job, turn, session, version = Handler._job_context(
        handler, {"payload": {"j": "job", "fence": "2"}})
    assert version["id"] == "v"
