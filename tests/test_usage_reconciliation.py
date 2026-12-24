"""v72.4 local contracts for usage event identity and attribution.

Database-level concurrency/idempotency is covered by
tests/test_usage_reconciliation_pg.py; these checks run without a database.
"""
import time
from unittest.mock import Mock

from agentone import api
from agentone.product import ProductStore
from agentone.turn_queue import enqueue_turn


def _version():
    return {"id": "v-1", "owner_id": "owner", "runtime_kind": "container",
            "mode": "configured", "image_ref": None, "image_digest": None,
            "capabilities": {"loop": {"mode": "standard"}}}


def _agent():
    return {"id": "ag-1", "owner_id": "owner", "spec": {"runtime_kind": "container"}}


def _session(**extra):
    s = {"owner_id": "owner", "agent_id": "ag-1", "id": "s-1",
         "version_id": "v-1", "deployment_id": None,
         "application_id": None, "end_user_id": None, "identity_id": None,
         "runtime_config": {}, "tenant_id": "tenant-a"}
    s.update(extra)
    return s


def test_enqueue_turn_records_turn_event_once_with_turn_key():
    ledger = Mock()
    ledger.enqueue.return_value = "job-1"
    product = Mock()
    product.get_turn.return_value = None
    product.get_version.return_value = _version()
    product.deployment_runtime_config.return_value = {}
    job = enqueue_turn(ledger, product, _agent(), _session(), "turn-1")
    assert job == "job-1"
    product.record_usage.assert_called_once()
    args, kwargs = product.record_usage.call_args
    assert args[:4] == ("owner", "turn", 1, "turn")
    assert kwargs["execution_id"] == "job-1"
    assert kwargs["event_key"] == "turn:turn-1"
    assert kwargs["tenant_id"] == "tenant-a"
    assert kwargs["dedupe_execution"] is True


def test_enqueue_turn_replay_repairs_missing_usage_with_same_key():
    ledger = Mock()
    product = Mock()
    product.get_turn.return_value = {
        "id": "turn-1", "job_id": "job-1", "owner_id": "owner",
        "session_id": "s-1", "application_id": None, "end_user_id": None}
    job = enqueue_turn(ledger, product, _agent(), _session(), "turn-1")
    assert job == "job-1"
    assert not ledger.enqueue.called
    product.record_usage.assert_called_once()
    args, kwargs = product.record_usage.call_args
    assert args[:4] == ("owner", "turn", 1, "turn")
    assert kwargs["execution_id"] == "job-1"
    assert kwargs["event_key"] == "turn:turn-1"
    assert kwargs["tenant_id"] == "tenant-a"
    assert kwargs["dedupe_execution"] is True


def test_record_model_usage_propagates_event_key_and_session_tenant():
    product = ProductStore.__new__(ProductStore)
    product.record_usage = Mock(return_value=True)
    session = _session(id="s-9", tenant_id="tenant-a")
    started = time.monotonic()
    product.record_model_usage(
        session, "job-9", "inference", "conn-1", started,
        {"usage": {"input_tokens": 3, "output_tokens": 2}},
        event_key="inference:req-1:primary")
    args, kwargs = product.record_usage.call_args
    assert args[:4] == ("owner", "model_call", 1, "call")
    assert kwargs["event_key"] == "inference:req-1:primary"
    assert kwargs["tenant_id"] == "tenant-a"
    assert kwargs["session_id"] == "s-9"
    assert kwargs["execution_id"] == "job-9"


def test_model_usage_event_keys_split_primary_backup_and_requests():
    p1, b1 = api._model_usage_event_keys({"budget_request_id": "req-1"})
    p2, b2 = api._model_usage_event_keys({"budget_request_id": "req-2"})
    assert p1 == "inference:req-1:primary"
    assert b1 == "inference:req-1:backup"
    assert len({p1, b1, p2, b2}) == 4
    # Legacy calls without budget_request_id still receive distinct keys per
    # actual request instead of sharing a job/turn-wide key.
    (la, lb), (lc, ld) = (api._model_usage_event_keys({}),
                          api._model_usage_event_keys({}))
    assert len({la, lb, lc, ld}) == 4
