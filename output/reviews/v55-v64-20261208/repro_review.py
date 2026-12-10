"""Read-only local reproductions; no database or cluster access."""
import hashlib
import json
from unittest.mock import MagicMock, Mock, patch

from agentone.product import ProductStore
from agentone.turn_queue import enqueue_turn
from agentone import worker
from contextlib import nullcontext


def probe_unbind():
    con = Mock()
    previous = ('revision-old', None, 'memory-old', {}, {}, 'harness', {}, None)
    def run(sql, **params):
        if 'SELECT d.generation,p.version_id,d.agent_id' in sql:
            return [(1, 'version', 'agent')]
        if 'SELECT id,model_connection_id,memory_instance_id,memory_policy' in sql:
            return [previous]
        return []
    con.run.side_effect = run
    ledger = Mock()
    ledger._tx.side_effect = lambda: nullcontext(con)
    product = ProductStore(ledger)
    with patch('agentone.product.lock_owner'), patch('agentone.product.require_active'), \
            patch.object(product, '_require_model_connection'), \
            patch.object(product, '_require_memory_instance'), \
            patch.object(product, '_validate_release_dependencies'), \
            patch.object(product, 'check_quota', return_value=True), \
            patch.object(product, '_sync_skill_distributions'):
        result = product.switch_deployment('owner', 'service', 'pub', memory_instance_id=None)
    assert result['memory_instance_id'] is None
    assert not any('UPDATE memory_instances SET deployment_id=NULL' in c.args[0]
                   for c in con.run.call_args_list)
    print('unbind: revision memory=None; no instance release UPDATE executed')


def probe_enqueue():
    product = Mock()
    product.get_turn.return_value = {"owner_id": "owner"}
    product.get_version.return_value = {
        "id": "v1", "mode": "configured", "runtime_kind": "container",
        "capabilities": {},
    }
    product.deployment_runtime_config.return_value = {
        "runtime_kind": "vm", "resources": {"cpu": "2"}}
    ledger = Mock()
    ledger.enqueue.return_value = "job"
    enqueue_turn(ledger, product, {"id": "agent"}, {
        "id": "session", "owner_id": "owner", "version_id": "v1",
        "deployment_id": "service",
        "runtime_config": {"runtime_kind": "cube", "resources": {"cpu": "1"}},
    }, "turn")
    payload = ledger.enqueue.call_args.args[1]
    assert payload["runtime_kind"] == "container"
    assert payload["runtime_config"]["runtime_kind"] == "vm"
    print("enqueue: pinned session=cube; current service=vm; actual job=container")


def probe_rollback():
    ledger = MagicMock()
    ledger._tx.return_value.__enter__.return_value.run.return_value = [
        ("publication-old", 1, "model-old", "memory-old")]
    product = ProductStore(ledger)
    product.get_deployment = Mock(return_value={"state": "ACTIVE", "generation": 2})
    product.release = Mock(return_value={})
    product.rollback("owner", "service")
    keys = set(product.release.call_args.kwargs)
    assert not keys.intersection({"capability_bindings", "runtime_config",
                                  "memory_policy", "backup_model_connection_id"})
    print("rollback: no previous capabilities/runtime/memory policy/backup passed")


def probe_pool():
    profile = hashlib.sha256(json.dumps({}, sort_keys=True).encode()).hexdigest()[:12]
    assert profile != "default"
    clean = ProductStore._runtime_config({"pool": {"profile": "large"}})
    assert "pool" not in clean
    print("pool: runner=default; worker=" + profile + "; config discards pool.profile")

    class StopProbe(BaseException):
        pass

    pool = Mock()
    pool.profile_pending.return_value = {"a": 2, "b": 2}
    pool.targets.return_value = [
        {"profile": "a", "weight": 1}, {"profile": "b", "weight": 9}]
    pool.desired.return_value = 2
    pool.ready_count.return_value = 0
    with patch.object(worker.container_pool, "ContainerPool", return_value=pool), \
            patch.object(worker.time, "sleep", side_effect=StopProbe):
        try:
            worker._pool_sizer(Mock())
        except StopProbe:
            pass
    targets = {c.args[0]: c.args[1] for c in pool.set_target.call_args_list}
    assert targets == {"a": 1, "b": 1, "default": 0}
    print("pool-sizer: queue a=b=2, weight a=1/b=9, desired a=b=1; default=0")


if __name__ == "__main__":
    probe_unbind()
    probe_enqueue()
    probe_rollback()
    probe_pool()
