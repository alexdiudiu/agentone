"""v53: turn failure notification fan-out and MCP approval binding."""

import contextlib
from unittest import mock

from agentone.product import ProductStore


class FakeConnection:
    def __init__(self):
        self.calls = []

    def run(self, sql, **params):
        self.calls.append((sql, params))
        if sql.strip().startswith("UPDATE agent_turns"):
            return [("session-1",)]
        if "FROM agent_turns t" in sql:
            return [("owner-1", "agent-1", "session-1")]
        return []


class FakeLedger:
    def __init__(self):
        self.connection = FakeConnection()

    @contextlib.contextmanager
    def _tx(self):
        yield self.connection


def test_failed_turn_notifies_owner_channel():
    ledger = FakeLedger()
    product = ProductStore(ledger)
    with mock.patch.object(product, "notify_event", return_value=1) as notify:
        assert product.finish_turn("turn-1", "FAILED", error="model down") is True
    notify.assert_called_once()
    owner, event, payload = notify.call_args.args
    assert owner == "owner-1"
    assert event == "turn_failed"
    assert payload["turn_id"] == "turn-1"
    assert payload["error"] == "model down"


def test_successful_turn_does_not_notify():
    ledger = FakeLedger()
    product = ProductStore(ledger)
    with mock.patch.object(product, "notify_event") as notify:
        product.finish_turn("turn-1", "SUCCEEDED")
    notify.assert_not_called()
