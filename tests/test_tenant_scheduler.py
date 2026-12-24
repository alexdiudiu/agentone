"""v72.3 tenant fair scheduling pure contracts (no database required)."""
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import config, tenant_scheduler


def test_effective_limit_uses_platform_ceiling_and_tenant_override():
    assert tenant_scheduler.effective_limit_value(4, None) == 4
    assert tenant_scheduler.effective_limit_value(4, 1) == 1
    assert tenant_scheduler.effective_limit_value(4, 2) == 2
    assert tenant_scheduler.effective_limit_value(4, 9) == 4
    with mock.patch.object(
            config, "ADMISSION_TENANT_MAX_INFLIGHT", 3):
        assert tenant_scheduler.global_limit() == 3
        assert tenant_scheduler.effective_limit_value(
            tenant_scheduler.global_limit(), 8) == 3


def test_runtime_kinds_cover_agent_turn_and_byo_image_turn():
    assert tenant_scheduler.RUNTIME_KINDS == ("agent_turn", "byo_image_turn")


def test_select_skips_tenant_at_limit_even_with_older_job():
    now = datetime.now(timezone.utc)
    rows = [
        ("a-old", "tenant-a", "agent_turn", now - timedelta(seconds=10)),
        ("b-new", "tenant-b", "agent_turn", now),
    ]
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"tenant-a": 1, "tenant-b": 0},
        limits={"tenant-a": 1, "tenant-b": 2}, seqs={})
    assert chosen[4] == "b-new"
    assert chosen[3] == "tenant-b"


def test_select_prefers_lower_active_then_lru_then_age_then_tenant():
    now = datetime.now(timezone.utc)
    rows = [
        ("h", "high", "agent_turn", now - timedelta(seconds=30)),
        ("l", "low", "agent_turn", now),
    ]
    # Both under limit; high has one active slot, low none -> low wins.
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"high": 1, "low": 0}, limits={"high": 2, "low": 2},
        seqs={"high": 1, "low": 9})
    assert chosen[4] == "l"
    # Both idle; least recently dispatched low wins despite older high job.
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"high": 0, "low": 0}, limits={"high": 2, "low": 2},
        seqs={"high": 5, "low": 2})
    assert chosen[4] == "l"
    # No dispatch history yet: oldest queued job wins.
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"high": 0, "low": 0}, limits={"high": 2, "low": 2},
        seqs={})
    assert chosen[4] == "h"
    # Equal age/active/seq: tenant id deterministic tie-break.
    same = datetime.now(timezone.utc)
    rows = [("b", "tenant-b", "agent_turn", same),
            ("a", "tenant-a", "agent_turn", same)]
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"tenant-a": 0, "tenant-b": 0},
        limits={"tenant-a": 1, "tenant-b": 1}, seqs={})
    assert chosen[3] == "tenant-a"


def test_select_returns_none_when_all_runtime_heads_are_at_limit():
    now = datetime.now(timezone.utc)
    rows = [("a", "tenant-a", "agent_turn", now)]
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"tenant-a": 2}, limits={"tenant-a": 2}, seqs={})
    assert chosen is None


def test_control_job_head_is_not_blocked_by_runtime_limit():
    now = datetime.now(timezone.utc)
    rows = [("m", "tenant-a", "memory_index", now)]
    chosen = tenant_scheduler.select_dispatch_candidate(
        rows, active={"tenant-a": 3}, limits={"tenant-a": 1}, seqs={})
    assert chosen[4] == "m"
