"""v64.2 local contract: enqueue_turn schedules by the session's pinned
service revision runtime configuration, not the raw agent-version kind or the
deployment's current generation config.

Covers (regression for Codex F02/F03):
  * a service revision that overrides runtime_kind=cube schedules the turn
    with runtime_kind=cube even when the agent version says container;
  * the pinned revision's image/template/network are what reaches the job;
  * a legacy session without a pinned runtime snapshot falls back to the
    deployment runtime config, not to a random default.
"""
import sys
import types
from unittest.mock import Mock

import pytest

sys.path.insert(0, "/Users/sonelu/Documents/ChatGPT/sandbox学习")


def make_module():
    import agentone.turn_queue as tq
    return tq


def _agent(spec=None):
    return {"id": "ag-1", "owner_id": "owner",
            "spec": spec or {"runtime_kind": "container"}}


def _version(runtime_kind="container", capabilities=None):
    return {"id": "v-1", "owner_id": "owner", "runtime_kind": runtime_kind,
            "mode": "configured", "image_ref": None, "image_digest": None,
            "capabilities": capabilities or {"loop": {"mode": "standard"}}}


def _session(runtime_cfg=None, deployment_id="dep-1", **extra):
    s = {"owner_id": "owner", "agent_id": "ag-1", "session_id": "s-1",
         "version_id": "v-1", "deployment_id": deployment_id,
         "id": "s-1", "application_id": None, "end_user_id": None,
         "identity_id": None, "runtime_config": runtime_cfg,
         "service_revision_id": "rev-1" if runtime_cfg is not None else None}
    s.update(extra)
    return s


def run_enqueue(module, session, version=None, agent=None,
                deployment_cfg=None):
    ledger = Mock()
    product = Mock()
    product.get_turn.return_value = None
    product.get_version.return_value = version or _version()
    product.deployment_runtime_config.return_value = deployment_cfg or {}
    payload_holder = {}

    def fake_enqueue(kind, payload, **kwargs):
        payload_holder["kind"] = kind
        payload_holder["payload"] = payload
        return "job-1"

    ledger.enqueue.side_effect = fake_enqueue

    job_id = module.enqueue_turn(
        ledger, product, agent or _agent(), session, "turn-1")
    return job_id, payload_holder["payload"], product


def test_service_revision_cube_kind_wins_over_version_container():
    import agentone.turn_queue as tq
    version = _version(runtime_kind="container")  # version says container
    session = _session(runtime_cfg={"runtime_kind": "cube",
                                    "protocol": "http",
                                    "template": "cube-tpl"})
    _, payload, _ = run_enqueue(tq, session, version=version)
    assert payload["runtime_kind"] == "cube"
    assert payload["template"] == "cube-tpl"
    assert payload["runtime_config"]["runtime_kind"] == "cube"


def test_service_revision_vm_image_reaches_job():
    import agentone.turn_queue as tq
    version = _version(runtime_kind="container")
    session = _session(runtime_cfg={"runtime_kind": "vm",
                                    "protocol": "http",
                                    "image_ref": "vm.img",
                                    "image_digest": "sha256:abc"})
    _, payload, _ = run_enqueue(tq, session, version=version)
    assert payload["runtime_kind"] == "vm"
    assert payload["image"] == "vm.img"
    assert payload["image_digest"] == "sha256:abc"


def test_revision_overrides_profile_and_commit_execution_kind():
    import agentone.turn_queue as tq
    version = _version(runtime_kind="container")
    session = _session(runtime_cfg={"runtime_kind": "cube",
                                    "protocol": "http",
                                    "pool": {"profile": "large"}})
    _, payload, product = run_enqueue(tq, session, version=version)
    assert payload["pool_profile"] == "large"
    # create_execution must record the effective (cube) kind.
    product.create_execution.assert_called_once()
    _, _, kind, _ = product.create_execution.call_args.args
    assert kind == "cube"


def test_legacy_session_falls_back_to_deployment_config():
    import agentone.turn_queue as tq
    version = _version(runtime_kind="container")
    # no pinned runtime snapshot -> fall back to deployment current config
    session = _session(runtime_cfg=None)
    dep_cfg = {"runtime_kind": "vm", "protocol": "http",
               "image_ref": "dep.img"}
    _, payload, _ = run_enqueue(tq, session, version=version,
                                deployment_cfg=dep_cfg)
    assert payload["runtime_kind"] == "vm"
    assert payload["image"] == "dep.img"


def test_session_without_deployment_stays_container_default():
    import agentone.turn_queue as tq
    version = _version(runtime_kind="container")
    session = _session(runtime_cfg=None, deployment_id=None)
    _, payload, _ = run_enqueue(tq, session, version=version)
    assert payload["runtime_kind"] == "container"