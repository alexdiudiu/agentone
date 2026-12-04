"""Rejected approvals terminate the product turn."""

from unittest.mock import Mock

from agentone.api import Handler


def test_rejected_approval_fails_turn_and_cancels_job():
    handler = object.__new__(Handler)
    handler.product = Mock()
    handler.ledger = Mock()
    handler._fail_turn_after_approval(
        {"id": "turn-1", "owner_id": "owner-1"}, "job-1", "REJECTED")
    handler.product.fail_turn_for_approval.assert_called_once_with(
        "owner-1", "turn-1", "job-1", "REJECTED")
    handler.product.audit.assert_called_once()


def test_approval_fallback_does_not_hide_convergence_failure():
    handler = object.__new__(Handler)
    handler.product = Mock()
    handler.product.fail_turn_for_approval.side_effect = RuntimeError("db down")
    handler.ledger = Mock()
    try:
        handler._fail_turn_after_approval(
            {"id": "turn-1", "owner_id": "owner-1"}, "job-1", "REJECTED")
    except RuntimeError:
        pass
    else:
        raise AssertionError("approval convergence failure was swallowed")
