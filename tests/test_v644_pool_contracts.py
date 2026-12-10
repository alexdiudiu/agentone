"""v64.4 local contracts: pool profile contract (F06/F07) and the pool
sizer's weighted, conserving integer allocation (F08).

Covers the Codex review regressions:
  * F06  register/claim/queue must share one profile contract;
  * F07  runtime_config normalization must persist pool.profile;
  * F08  weight participates in desired-pod math and no target is lost to
        rounding (and the sizer does not crash on the first DB error).
"""
import sys

import pytest

sys.path.insert(0, "/Users/sonelu/Documents/ChatGPT/sandbox学习")

from agentone import worker
from agentone.product import ProductError, ProductStore


# ---------------------------------------------------------------- F07
def test_runtime_config_normalizes_pool_profile():
    cfg = ProductStore._runtime_config(
        {"runtime_kind": "container", "protocol": "http",
         "pool": {"profile": "large"}})
    assert cfg["pool"] == {"profile": "large"}


def test_runtime_config_defaults_pool_profile():
    cfg = ProductStore._runtime_config(
        {"runtime_kind": "container", "protocol": "http"})
    assert cfg["pool"] == {"profile": "default"}


def test_runtime_config_rejects_bad_pool_profile():
    with pytest.raises(ProductError):
        ProductStore._runtime_config(
            {"runtime_kind": "container", "protocol": "http",
             "pool": {"profile": "bad profile!"}})
    with pytest.raises(ProductError):
        ProductStore._runtime_config(
            {"runtime_kind": "container", "protocol": "http",
             "pool": "not-an-object"})


# ---------------------------------------------------------------- F08
def test_weighted_desired_respects_weight():
    # Equal pending (5/5) but weight 1 vs 9: the heavy profile must dominate.
    out = worker._weighted_desired(
        budget=10, profiles=["a", "b"],
        pending_by_profile={"a": 5, "b": 5},
        weights={"a": 1, "b": 9})
    assert out["a"] == 1, out
    assert out["b"] == 9, out
    assert sum(out.values()) == 10


def test_weighted_desired_conserves_budget_no_lost_targets():
    # Equal queues, total budget 1: the old independent round() produced
    # 0/0 for both.  The conserving floor+remainder must hand the single
    # target to exactly one profile (sum == budget, none above budget).
    out = worker._weighted_desired(
        budget=1, profiles=["a", "b"],
        pending_by_profile={"a": 2, "b": 2},
        weights={"a": 1, "b": 1})
    assert sum(out.values()) == 1, out
    assert out["a"] in (0, 1) and out["b"] in (0, 1)
    assert (out["a"], out["b"]) in ((1, 0), (0, 1))


def test_weighted_desired_idle_pool_returns_zeros():
    out = worker._weighted_desired(
        budget=4, profiles=["default", "large"],
        pending_by_profile={"default": 0, "large": 0},
        weights={"default": 1, "large": 5})
    assert out == {"default": 0, "large": 0}


def test_weighted_desired_sums_to_budget_in_mixed_case():
    # Busy + idle profile: the busy one gets everything, still no rounding loss.
    out = worker._weighted_desired(
        budget=3, profiles=["a", "idle"],
        pending_by_profile={"a": 7, "idle": 0},
        weights={"a": 1, "idle": 1})
    assert out["a"] == 3, out
    assert out["idle"] == 0
    assert sum(out.values()) == 3


def test_sizer_uses_real_logger_not_undefined_ledger_log():
    src = open(worker.__file__).read()
    assert "_weighted_desired" in src
    assert "ledger_log.exception" not in src
    assert "log.exception(\"pool sizer failed\")" in src


# ---------------------------------------------------------------- F06
def test_worker_assign_uses_payload_pool_profile():
    """Worker must claim by the job payload's pool_profile, never by a hash of
    the (possibly empty) resources object."""
    src = open(worker.__file__).read()
    # The pool-claim branch must read the shared payload contract.
    assert 'payload.get("pool_profile") or "default"' in src
    # No remaining resources-hash profile derivation in the runtime branch.
    handle = src.split("def handle(self, job):")[1]
    pool_section = handle.split("def _")[0]
    assert "hashlib.sha256(\n                    json.dumps(create_spec.get(\"resources\")" not in pool_section
    assert "container_pool.enabled()" in pool_section