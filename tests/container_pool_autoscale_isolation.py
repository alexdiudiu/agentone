#!/usr/bin/env python3
"""Isolated v72.1 Container pool autoscaler acceptance (no Kubernetes).

Run only with LEDGER_DSN on a dedicated *_test database.  Uses the real ledger,
ContainerPool, pool-sizer pass and controller with a fake Deployment/Pod scaler.
Output contains only synthetic identifiers and command conclusions.
"""
import json
import os
import sys
import time

from agentone import config, container_pool, container_pool_autoscaler as autoscaler
from agentone import worker
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")
if not DSN:
    print("LEDGER_DSN must point at a dedicated *_test database", file=sys.stderr)
    sys.exit(2)


class FakeScaler:
    def __init__(self):
        self.deployments = {}
        self.pods = []
        self.scales = []
        self.fail_scale = 0
        self.fail_list = 0
        self.fail_pods = 0

    def add_deployment(self, name, profile, replicas=0):
        self.deployments[name] = {
            "name": name, "profile": profile, "replicas": int(replicas)}

    def list_deployments(self):
        if self.fail_list:
            self.fail_list -= 1
            raise RuntimeError("simulated list failure")
        return [dict(item) for item in self.deployments.values()]

    def list_pods(self):
        if self.fail_pods:
            self.fail_pods -= 1
            raise RuntimeError("simulated pod list failure")
        return [dict(item) for item in self.pods]

    def scale(self, name, replicas):
        if self.fail_scale:
            self.fail_scale -= 1
            raise RuntimeError("simulated scale failure")
        self.scales.append((name, int(replicas)))
        self.deployments[name]["replicas"] = int(replicas)


def main():
    db = Ledger(DSN)
    ensure_test_database(db.current_database())
    db.init_schema(reset=True)
    pool = container_pool.ContainerPool(db)
    pool.init()
    with db._tx(privileged=True) as con:
        con.run("DELETE FROM container_pool_entries")
        con.run("DELETE FROM pool_targets")
    config.CONTAINER_POOL_TOKEN = "isolated-pool-token"
    config.CONTAINER_POOL_AUTOSCALE = True
    config.CONTAINER_POOL_MAX = 4
    config.CONTAINER_POOL_MIN = 0
    config.CONTAINER_POOL_PROFILES = ("default", "large")
    config.WORKLOAD_KEY = "isolated-workload-key"

    checks = []

    def check(label, ok, **detail):
        row = {"check": label, "passed": bool(ok)}
        row.update(detail)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        if not ok:
            raise RuntimeError(label)
        checks.append(label)

    def settings(minimum=0, delay=30, max_age=180):
        return autoscaler.AutoscaleSettings(
            enabled=True, min_replicas=minimum, max_replicas=4,
            scale_down_delay=delay, target_max_age=max_age,
            namespace="agentone-pool")

    def enqueue(profile, agent, workers="w-iso"):
        job_id = db.enqueue("agent_turn", {
            "kind": "agent_turn", "agent_id": agent,
            "runtime_kind": "container", "turn_id": "turn-" + agent,
            "pool_profile": profile}, tenant="u1")
        claimed = db.claim(workers, lease_seconds=60, job_id=job_id)
        db.start(job_id, workers, claimed["fence_token"])
        return job_id, claimed["fence_token"], workers

    def register_pod(name, profile):
        result = pool.register(name, profile=profile)
        return result["runner_token"]

    scaler = FakeScaler()
    scaler.add_deployment("pool-default", "default", 0)
    scaler.add_deployment("pool-large", "large", 0)

    # 1. Queue pressure drives per-profile decisions and actual replica changes.
    queued = []
    for index in range(6):
        queued.append(db.enqueue("agent_turn", {
            "kind": "agent_turn", "agent_id": "agent-d%d" % index,
            "turn_id": "queue-d%d" % index, "pool_profile": "default"},
            tenant="u1"))
    for index in range(2):
        queued.append(db.enqueue("agent_turn", {
            "kind": "agent_turn", "agent_id": "agent-l%d" % index,
            "turn_id": "queue-l%d" % index, "pool_profile": "large"},
            tenant="u1"))
    applied = worker._pool_sizer_pass(pool)
    targets = {row["profile"]: row for row in pool.targets()}
    check("pool-sizer partitions queue pressure by profile",
          applied["default"]["pending"] == 6
          and applied["large"]["pending"] == 2
          and applied["default"]["desired"] == 3
          and applied["large"]["desired"] == 1
          and targets["default"]["desired"] == 3
          and targets["large"]["desired"] == 1,
          pool_targets={p: {"pending": t["pending"], "desired": t["desired"]}
                        for p, t in targets.items()})
    controller = autoscaler.ContainerPoolAutoscaler(
        db, scaler, clock=lambda: 0.0)
    actions = controller.reconcile_once(settings(delay=30))
    scales = {a["profile"]: a["to"] for a in actions if a["action"] == "scale_up"}
    check("controller scales labeled Deployments to per-profile targets",
          scales == {"default": 3, "large": 1}
          and scaler.deployments["pool-default"]["replicas"] == 3
          and scaler.deployments["pool-large"]["replicas"] == 1,
          actions=[{"profile": a.get("profile"), "action": a["action"],
                    "to": a.get("to")} for a in actions
                   if a["action"] == "scale_up"])
    tokens = {}
    for index in range(3):
        name = "pool-default-%d" % index
        scaler.pods.append({"name": name, "profile": "default", "deleting": False})
        tokens[name] = register_pod(name, "default")
    scaler.pods.append({"name": "pool-large-1", "profile": "large", "deleting": False})
    tokens["pool-large-1"] = register_pod("pool-large-1", "large")
    check("new profile Runners register READY with independent identities",
          pool.ready_count("default") == 3 and pool.ready_count("large") == 1,
          default_ready=pool.ready_count("default"),
          large_ready=pool.ready_count("large"))
    job_d, fence_d, worker_d = enqueue("default", "agent-hit-d")
    job_l, fence_l, worker_l = enqueue("large", "agent-hit-l")
    assigned_d = pool.assign(job_d, worker_d, fence_d, profile="default")
    assigned_l = pool.assign(job_l, worker_l, fence_l, profile="large")
    check("profile turns hit only their own profile runner",
          assigned_d["pod"].startswith("pool-default-")
          and assigned_l["pod"] == "pool-large-1",
          default_pod=assigned_d["pod"], large_pod=assigned_l["pod"])
    pool.done(assigned_l["pod"], job_l, tokens[assigned_l["pod"]])
    # Leave one default task CLAIMED to exercise in-flight protection below.

    # 2. Drain the queue, scale-down delay, in-flight protection and drain gate.
    for job_id in queued:
        with db._tx() as con:
            state = con.run("SELECT state FROM ledger_jobs WHERE id=:j", j=job_id)[0][0]
        if state == "QUEUED":
            db.cancel_job(job_id, tenant="u1")
    worker._pool_sizer_pass(pool)
    targets = {row["profile"]: row for row in pool.targets()}
    check("idle queue drives desired targets to zero",
          targets["default"]["desired"] == 0 and targets["large"]["desired"] == 0,
          desired={p: t["desired"] for p, t in targets.items()})
    now = [100.0]
    controller = autoscaler.ContainerPoolAutoscaler(
        db, scaler, clock=lambda: now[0])
    delayed = controller.reconcile_once(settings(delay=30))
    check("scale-down waits for configured delay",
          all(a["action"] == "scale_down_delayed" for a in delayed)
          and scaler.deployments["pool-default"]["replicas"] == 3,
          actions=[a["action"] for a in delayed])
    now[0] += 31
    inflight = controller.reconcile_once(settings(delay=30))
    default_action = next(a for a in inflight if a["profile"] == "default")
    check("in-flight CLAIMED default task defers scale-down",
          default_action["action"] == "scale_down_deferred"
          and default_action["reason"] == "inflight"
          and scaler.deployments["pool-default"]["replicas"] == 3,
          claimed=default_action.get("claimed"))
    # Large has no in-flight task: drains and scales down; Pods converge.
    large_actions = [a["action"] for a in inflight if a["profile"] == "large"]
    check("idle profile large drains and scales down",
          "drain_started" in large_actions and "scale_down" in large_actions
          and scaler.deployments["pool-large"]["replicas"] == 0,
          actions=large_actions)
    scaler.pods = [p for p in scaler.pods if p["profile"] != "large"]
    done_large = controller.reconcile_once(settings(delay=30))
    check("large scale-down retires removed Pod entry and clears drain",
          any(a["action"] == "scale_down_completed" and a["profile"] == "large"
              and a["entries_retired"] == 1 for a in done_large)
          and pool.target("large")["draining"] is False)
    # Complete the in-flight default task; gate then drains default safely.
    pool.done(assigned_d["pod"], job_d, tokens[assigned_d["pod"]])
    gate_job, gate_fence, gate_worker = enqueue("default", "agent-gate")
    action_d = controller.reconcile_once(settings(delay=30))
    default_drain = [a["action"] for a in action_d if a["profile"] == "default"]
    check("default drains and scales down after in-flight task completes",
          "drain_started" in default_drain and "scale_down" in default_drain
          and scaler.deployments["pool-default"]["replicas"] == 0,
          actions=default_drain)
    # Validate assignment gate: while draining, assign returns None (cold path).
    gated = pool.assign(gate_job, gate_worker, gate_fence, profile="default")
    check("draining profile refuses new pool assignment",
          gated is None and pool.target("default")["draining"] is True)
    scaler.pods = []
    restarted = autoscaler.ContainerPoolAutoscaler(
        db, scaler, clock=lambda: now[0])
    final = restarted.reconcile_once(settings(delay=30))
    check("controller restart completes persisted drain and retires default entries",
          any(a["action"] == "scale_down_completed" and a["profile"] == "default"
              and a["entries_retired"] == 3 for a in final)
          and pool.target("default")["draining"] is False
          and pool.ready_count("default") == 0,
          actions=[a["action"] for a in final])
    canceled = db.cancel_job(gate_job, tenant="u1")
    check("gate test fixture cleaned", bool(canceled))

    # 3. Minimum floor, API failure retry, and invalid target behavior.
    pool.set_target("default", 0, 0, 0)
    controller = autoscaler.ContainerPoolAutoscaler(
        db, scaler, clock=lambda: now[0])
    floor = controller.reconcile_once(settings(minimum=1, delay=0))
    check("configured minimum floor scales an idle profile up to min",
          any(a["action"] == "scale_up" and a.get("to") == 1 for a in floor)
          and scaler.deployments["pool-default"]["replicas"] == 1,
          actions=[a["action"] for a in floor])
    pool.set_target("default", 2, 0, 4)
    scaler.fail_scale = 1
    failed = controller.reconcile_once(settings(minimum=1, delay=0))
    check("transient scale API failure is reported and retried",
          failed[0]["action"] == "scale_failed"
          and scaler.deployments["pool-default"]["replicas"] == 1,
          action=failed[0]["action"])
    retried = controller.reconcile_once(settings(minimum=1, delay=0))
    check("next pass converges after scale API failure",
          any(a["action"] == "scale_up" and a.get("to") == 2 for a in retried)
          and scaler.deployments["pool-default"]["replicas"] == 2,
          actions=[a["action"] for a in retried])
    # Missing target row is a no-op; stale target is rejected and clears drain.
    before_missing = scaler.deployments["pool-large"]["replicas"]
    with db._tx(privileged=True) as con:
        con.run("DELETE FROM pool_targets WHERE profile='large'")
    missing = controller.reconcile_once(settings(minimum=1, delay=0))
    missing_large = next(a for a in missing if a["profile"] == "large")
    check("missing target is a no-op",
          missing_large["action"] == "no_target"
          and scaler.deployments["pool-large"]["replicas"] == before_missing,
          action=missing_large["action"],
          replicas=scaler.deployments["pool-large"]["replicas"])
    with db._tx(privileged=True) as con:
        con.run("""UPDATE pool_targets
                      SET updated_at=now()-interval '10 minutes', draining=TRUE
                    WHERE profile='default'""")
    stale = controller.reconcile_once(settings(minimum=1, delay=0))
    stale_default = next(a for a in stale if a["profile"] == "default")
    check("stale target is rejected without changing replicas and clears drain",
          stale_default["action"] == "invalid_target"
          and stale_default["reason"] == "stale"
          and scaler.deployments["pool-default"]["replicas"] == 2
          and pool.target("default")["draining"] is False,
          action=stale_default["action"])
    check("all isolated autoscaler checks passed", len(checks) >= 12,
          total=len(checks))


if __name__ == "__main__":
    main()
