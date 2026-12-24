"""v72.1 Container pool autoscaler unit contracts (no database required)."""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import container_pool_autoscaler as autoscaler


class FakeScaler:
    def __init__(self, deployments=None, pods=None, fail_scale=0,
                 fail_list=0, fail_pods=0):
        self.deployments = deployments or []
        self.pods = pods or []
        self.fail_scale = fail_scale
        self.fail_list = fail_list
        self.fail_pods = fail_pods
        self.scales = []

    def list_deployments(self):
        if self.fail_list:
            self.fail_list -= 1
            raise RuntimeError("api")
        return [dict(item) for item in self.deployments]

    def list_pods(self):
        if self.fail_pods:
            self.fail_pods -= 1
            raise RuntimeError("api")
        return [dict(item) for item in self.pods]

    def scale(self, name, replicas):
        if self.fail_scale:
            self.fail_scale -= 1
            raise RuntimeError("api")
        self.scales.append((name, int(replicas)))
        for item in self.deployments:
            if item.get("name") == name:
                item["replicas"] = int(replicas)


class FakePool:
    def __init__(self, target=None, claimed=0, entries=None, draining=False):
        self.row = target
        if self.row is not None:
            self.row = dict(self.row)
            self.row["draining"] = bool(draining or self.row.get("draining"))
            self.row.setdefault("age_seconds", 1.0)
        self.claimed = claimed
        self.entries = set(entries or [])
        self.ended = []
        self.reconciled = []
        self.cleared = 0

    def target(self, profile):
        return dict(self.row) if self.row is not None else None

    def claimed_count(self, profile):
        return self.claimed

    def begin_drain(self, profile):
        if self.row is None:
            return {"started": False, "reason": "no_target", "claimed": 0}
        if self.claimed:
            self.row["draining"] = False
            return {"started": False, "reason": "inflight",
                    "claimed": self.claimed}
        self.row["draining"] = True
        return {"started": True, "reason": None, "claimed": 0}

    def end_drain(self, profile):
        self.ended.append(profile)
        if self.row is not None:
            self.row["draining"] = False

    def clear_draining(self):
        cleared = 1 if (self.row and self.row.get("draining")) else 0
        if self.row:
            self.row["draining"] = False
        self.cleared += cleared
        return cleared

    def reconcile_entries(self, profile, live_pods):
        live = set(live_pods or [])
        removed = self.entries - live
        self.entries -= removed
        self.reconciled.append((profile, sorted(live), sorted(removed)))
        return len(removed)


def row(desired, pending=0, ready=0, age=1.0, draining=False):
    return {"desired": desired, "ready": ready, "pending": pending,
            "age_seconds": age, "draining": draining}


def settings(enabled=True, minimum=0, maximum=4, delay=30, max_age=180):
    return autoscaler.AutoscaleSettings(
        enabled=enabled, min_replicas=minimum, max_replicas=maximum,
        scale_down_delay=delay, target_max_age=max_age,
        namespace="agentone-pool")


def deployment(name="agentone-container-pool", profile="default", replicas=1):
    return {"name": name, "profile": profile, "replicas": replicas}


def test_settings_clamp_min_max_and_profile_derivation():
    assert settings(minimum=1, maximum=4).clamped(0) == 1
    assert settings(minimum=1, maximum=4).clamped(9) == 4
    assert settings(minimum=5, maximum=2).clamped(1) == 2
    assert autoscaler._deployment_profile({"profile": "large"}) == "large"
    assert autoscaler._deployment_profile(
        {"labels": {"agentone.io/pool-profile": "a"}}) == "a"
    assert autoscaler._deployment_profile(
        {"env": {"AGENTONE_POOL_PROFILE": "b"}}) == "b"
    assert autoscaler._deployment_profile({}) == "default"


def test_disabled_clears_draining_without_touching_deployments():
    scaler = FakeScaler([deployment()])
    pool = FakePool(row(2, draining=True))
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool).reconcile_once(settings(enabled=False))
    assert scaler.scales == []
    assert actions == [{"action": "disabled", "cleared_draining": 1}]


def test_no_or_invalid_target_is_a_noop_and_clears_drain():
    for target, reason in (
            (None, "no_target"),
            (row(2, age=999), "stale"),
            (row(-1), "desired")):
        scaler = FakeScaler([deployment(replicas=2)])
        pool = FakePool(target, draining=True)
        actions = autoscaler.ContainerPoolAutoscaler(
            None, scaler, pool=pool).reconcile_once(settings())
        assert scaler.scales == []
        assert actions[0]["action"] in ("no_target", "invalid_target")
        if target is not None:
            assert actions[0]["reason"] == reason
            assert pool.ended == ["default"]


def test_scale_up_and_clamping_are_immediate():
    scaler = FakeScaler([deployment(replicas=1)])
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=FakePool(row(9, pending=8))).reconcile_once(
            settings(maximum=3))
    assert scaler.scales == [("agentone-container-pool", 3)]
    assert actions[0]["action"] == "scale_up"
    assert actions[0]["from"] == 1 and actions[0]["to"] == 3


def test_scale_down_delay_inflight_protection_and_completion():
    now = [100.0]
    scaler = FakeScaler([deployment(replicas=2)], pods=[
        {"name": "pool-a", "profile": "default", "deleting": False},
        {"name": "pool-b", "profile": "default", "deleting": False},
    ])
    pool = FakePool(row(0), claimed=1, entries={"pool-a", "pool-b"})
    controller = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool, clock=lambda: now[0])
    first = controller.reconcile_once(settings(delay=30))
    assert first[0]["action"] == "scale_down_delayed"
    assert scaler.scales == []
    now[0] += 10
    assert controller.reconcile_once(settings(delay=30))[0]["action"] == \
        "scale_down_delayed"
    now[0] += 25
    deferred = controller.reconcile_once(settings(delay=30))
    assert deferred[0]["action"] == "scale_down_deferred"
    assert deferred[0]["reason"] == "inflight"
    assert scaler.scales == []
    # The in-flight task finishes; draining starts and the Deployment shrinks.
    pool.claimed = 0
    started = controller.reconcile_once(settings(delay=30))
    assert [a["action"] for a in started] == ["drain_started", "scale_down"]
    assert scaler.scales == [("agentone-container-pool", 0)]
    assert pool.row["draining"] is True
    # Pods converge to zero: entries are retired and the drain gate clears.
    scaler.pods = []
    done = controller.reconcile_once(settings(delay=30))
    assert done == [{"action": "scale_down_completed", "profile": "default",
                     "target": 0, "live_pods": 0, "entries_retired": 2}]
    assert pool.row["draining"] is False
    assert pool.ended == ["default"]


def test_scale_down_retries_after_api_failure_and_survives_restart():
    scaler = FakeScaler([deployment(replicas=2)], pods=[
        {"name": "pool-a", "profile": "default", "deleting": False},
    ], fail_scale=1)
    pool = FakePool(row(1), draining=True, entries={"pool-a", "pool-b"})
    # A restarted controller sees persisted draining=true and retries scale.
    controller = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool, clock=lambda: 0.0)
    first = controller.reconcile_once(settings(delay=30))
    assert first[0]["action"] == "scale_failed"
    assert pool.row["draining"] is True
    second = controller.reconcile_once(settings(delay=30))
    assert [a["action"] for a in second] == ["scale_down", "drain_wait"]
    assert scaler.scales == [("agentone-container-pool", 1)]
    # Restart controller: persisted draining resumes and retires the removed pod.
    scaler.deployments[0]["replicas"] = 1
    fresh = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool, clock=lambda: 0.0)
    done = fresh.reconcile_once(settings(delay=30))
    assert done[0]["action"] == "scale_down_completed"
    assert pool.entries == {"pool-a"}
    assert pool.row["draining"] is False


def test_scale_up_aborts_drain_and_duplicate_profiles_are_skipped():
    scaler = FakeScaler([deployment(replicas=1)], pods=[
        {"name": "pool-a", "profile": "default", "deleting": False}])
    pool = FakePool(row(3), draining=True)
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool).reconcile_once(settings())
    assert [a["action"] for a in actions] == ["drain_aborted", "scale_up"]
    assert scaler.scales == [("agentone-container-pool", 3)]
    assert pool.row["draining"] is False

    scaler = FakeScaler([deployment("pool-1", "default", 0),
                         deployment("pool-2", "default", 0)])
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=FakePool(row(2))).reconcile_once(settings())
    assert any(a["action"] == "duplicate_profile" for a in actions)
    assert scaler.scales == []


def test_steady_pass_retires_entries_for_missing_pods_only():
    scaler = FakeScaler([deployment(replicas=1)], pods=[
        {"name": "pool-live", "profile": "default", "deleting": False},
        {"name": "pool-old", "profile": "default", "deleting": True}])
    pool = FakePool(row(1), entries={"pool-live", "pool-ghost"})
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool).reconcile_once(settings())
    assert any(a["action"] == "entries_retired" and a["count"] == 1
               for a in actions)
    assert pool.entries == {"pool-live"}


def test_scaler_list_failure_is_isolated():
    scaler = FakeScaler([deployment()], fail_list=1)
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=FakePool(row(1))).reconcile_once(settings())
    assert actions[0]["action"] == "list_deployments_failed"

    scaler = FakeScaler([deployment(replicas=1)], pods=[], fail_pods=1)
    pool = FakePool(row(0), entries={"pool-a"})
    actions = autoscaler.ContainerPoolAutoscaler(
        None, scaler, pool=pool, clock=lambda: 0.0).reconcile_once(
            settings(delay=0))
    # Pod list failure still allows the scale patch but leaves the drain open
    # until a later pass can confirm the live Pods and retire old entries.
    assert [a["action"] for a in actions] == ["drain_started", "scale_down"]
    assert pool.row["draining"] is True
    assert pool.entries == {"pool-a"}


def test_kubernetes_scaler_maps_profiles_and_scales_by_patch():
    def dep(name, labels, env):
        return SimpleNamespace(
            metadata=SimpleNamespace(name=name, labels=labels),
            spec=SimpleNamespace(
                replicas=0,
                template=SimpleNamespace(spec=SimpleNamespace(containers=[
                    SimpleNamespace(
                        name="runner",
                        env=[SimpleNamespace(name=k, value=v)
                             for k, v in env.items()])]))))
    deployments = [
        dep("agentone-container-pool",
            {"app": "agentone-container-pool"},
            {"AGENTONE_POOL_PROFILE": "default"}),
        dep("agentone-container-pool-large",
            {"app": "agentone-container-pool",
             "agentone.io/pool-profile": "large"}, {}),
    ]
    pods = [
        SimpleNamespace(metadata=SimpleNamespace(
            name="pool-default-1",
            labels={"app": "agentone-container-pool"},
            deletion_timestamp=None)),
        SimpleNamespace(metadata=SimpleNamespace(
            name="pool-large-1",
            labels={"app": "agentone-container-pool",
                    "agentone.io/pool-profile": "large"},
            deletion_timestamp="now")),
    ]

    class Apps:
        def __init__(self):
            self.patches = []

        def list_namespaced_deployment(self, namespace, label_selector=None):
            assert namespace == "agentone-pool"
            assert label_selector == "app=agentone-container-pool"
            return SimpleNamespace(items=deployments)

        def patch_namespaced_deployment(self, name, namespace, body):
            self.patches.append((namespace, name, body))

    class Core:
        def list_namespaced_pod(self, namespace, label_selector=None):
            return SimpleNamespace(items=pods)

    apps = Apps()
    scaler = autoscaler.KubernetesPoolScaler(
        "agentone-pool", apps=apps, core=Core())
    listed = {d["name"]: d["profile"] for d in scaler.list_deployments()}
    assert listed == {"agentone-container-pool": "default",
                      "agentone-container-pool-large": "large"}
    assert scaler.list_pods() == [
        {"name": "pool-default-1", "profile": "default", "deleting": False},
        {"name": "pool-large-1", "profile": "large", "deleting": True}]
    scaler.scale("agentone-container-pool-large", 3)
    assert apps.patches == [
        ("agentone-pool", "agentone-container-pool-large",
         {"spec": {"replicas": 3}})]
