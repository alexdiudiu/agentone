"""v72.1 Container warm-pool autoscaler.

The existing pool-sizer writes per-profile desired counts to ``pool_targets``.
This controller reconciles those decisions into the replica count of labeled
Runner Deployments in the pool namespace:

* scale up immediately; scale down only after a configurable delay and after
  atomically draining the profile so no new pool assignment can race with the
  Deployment scale-down;
* in-flight CLAIMED entries are never interrupted (scale-down is deferred until
  they finish);
* entries for Pods removed by the scale-down are marked RETIRED after the
  Deployment reaches the desired replica count;
* invalid/missing/stale targets are a no-op; controller restarts and transient
  Kubernetes API failures converge on the next pass.

No Kubernetes create/delete/exec permission is used: only Deployment
get/list/patch and Pod get/list in the configured pool namespace.
"""
import json
import logging
import time
from dataclasses import dataclass

from . import config
from . import container_pool

log = logging.getLogger("agentone.pool_autoscaler")

PROFILE_LABEL = "agentone.io/pool-profile"
PROFILE_ENV = "AGENTONE_POOL_PROFILE"
MANAGED_SELECTOR = "app=agentone-container-pool"


@dataclass(frozen=True)
class AutoscaleSettings:
    enabled: bool
    min_replicas: int
    max_replicas: int
    scale_down_delay: float
    target_max_age: float
    namespace: str

    @classmethod
    def from_config(cls):
        return cls(
            enabled=bool(getattr(config, "CONTAINER_POOL_AUTOSCALE", False)),
            min_replicas=int(getattr(config, "CONTAINER_POOL_MIN", 0)),
            max_replicas=int(getattr(config, "CONTAINER_POOL_MAX", 4)),
            scale_down_delay=float(getattr(
                config, "CONTAINER_POOL_SCALE_DOWN_DELAY_SECONDS", 60)),
            target_max_age=float(getattr(
                config, "CONTAINER_POOL_TARGET_MAX_AGE_SECONDS", 180)),
            namespace=str(getattr(
                config, "CONTAINER_POOL_NAMESPACE", "agentone-pool")),
        )

    def clamped(self, desired):
        maximum = max(0, self.max_replicas)
        minimum = max(0, min(maximum, self.min_replicas))
        return max(minimum, min(maximum, int(desired)))


def _deployment_profile(deployment):
    profile = str(deployment.get("profile") or "").strip()
    if profile:
        return profile
    labels = deployment.get("labels") or {}
    profile = str(labels.get(PROFILE_LABEL) or "").strip()
    if profile:
        return profile
    env = deployment.get("env") or {}
    profile = str(env.get(PROFILE_ENV) or "").strip()
    return profile or "default"


class ContainerPoolAutoscaler:
    def __init__(self, ledger, scaler, pool=None, clock=None, logger=None):
        self.ledger = ledger
        self.scaler = scaler
        self.pool = pool or container_pool.ContainerPool(ledger)
        self.clock = clock or time.monotonic
        self.log = logger or log
        self._down_since = {}

    def _clear_draining(self, profile, actions):
        # A missing/stale target must not leave a profile permanently gated.
        try:
            current = self.pool.target(profile)
            if current and current.get("draining"):
                self.pool.end_drain(profile)
        except Exception:
            self.log.exception("autoscaler could not clear drain for %s", profile)

    def _finish_drain(self, profile, want, deployment, pods, live_by_profile):
        actions = []
        if pods is None:
            actions.append({"action": "drain_wait", "profile": profile,
                            "target": want, "reason": "pods_unavailable"})
            return actions
        current = int(deployment.get("replicas") or 0)
        if current != want:
            actions.append({"action": "drain_wait", "profile": profile,
                            "target": want, "replicas": current,
                            "reason": "replicas"})
            return actions
        live = list(live_by_profile.get(profile, []))
        if len(live) != want:
            actions.append({"action": "drain_wait", "profile": profile,
                            "target": want, "live_pods": len(live),
                            "reason": "pods"})
            return actions
        claimed = self.pool.claimed_count(profile)
        if claimed:
            actions.append({"action": "drain_wait", "profile": profile,
                            "target": want, "claimed": claimed,
                            "reason": "inflight"})
            return actions
        retired = self.pool.reconcile_entries(profile, live)
        self.pool.end_drain(profile)
        self._down_since.pop(profile, None)
        actions.append({"action": "scale_down_completed", "profile": profile,
                        "target": want, "live_pods": len(live),
                        "entries_retired": retired})
        return actions

    def reconcile_once(self, settings=None):
        settings = settings or AutoscaleSettings.from_config()
        actions = []
        if not settings.enabled:
            try:
                cleared = self.pool.clear_draining()
            except Exception:
                self.log.exception("autoscaler clear-draining failed")
                cleared = 0
            if cleared:
                actions.append({"action": "disabled", "cleared_draining": cleared})
            return actions
        try:
            deployments = list(self.scaler.list_deployments())
        except Exception as exc:
            self.log.warning("autoscaler list deployments failed: %s",
                             type(exc).__name__)
            return [{"action": "list_deployments_failed",
                     "reason": type(exc).__name__}]
        try:
            pods = list(self.scaler.list_pods())
        except Exception as exc:
            self.log.warning("autoscaler list pods failed: %s",
                             type(exc).__name__)
            pods = None
        live_by_profile = {}
        if pods is not None:
            for pod in pods:
                if pod.get("deleting"):
                    continue
                profile = str(pod.get("profile") or "default")
                live_by_profile.setdefault(profile, []).append(str(pod.get("name")))
        by_profile = {}
        for deployment in deployments:
            profile = _deployment_profile(deployment)
            if not profile:
                actions.append({"action": "skip_invalid_deployment",
                                "name": deployment.get("name")})
                continue
            if profile in by_profile:
                # Ambiguous capacity mapping: never guess between deployments.
                actions.append({"action": "duplicate_profile",
                                "profile": profile,
                                "name": deployment.get("name")})
                by_profile[profile] = None
                continue
            by_profile[profile] = deployment
        for profile in sorted(p for p, d in by_profile.items() if d is not None):
            deployment = by_profile[profile]
            name = str(deployment.get("name") or "")
            current = int(deployment.get("replicas") or 0)
            row = self.pool.target(profile)
            if row is None:
                self._clear_draining(profile, actions)
                self._down_since.pop(profile, None)
                actions.append({"action": "no_target", "profile": profile,
                                "replicas": current})
                continue
            age = row.get("age_seconds")
            if (age is None or (settings.target_max_age is not None
                                and float(age) > settings.target_max_age)):
                self._clear_draining(profile, actions)
                self._down_since.pop(profile, None)
                actions.append({"action": "invalid_target", "profile": profile,
                                "reason": "stale", "age_seconds": age})
                continue
            try:
                desired = int(row.get("desired"))
            except (TypeError, ValueError):
                desired = -1
            if desired < 0:
                self._clear_draining(profile, actions)
                self._down_since.pop(profile, None)
                actions.append({"action": "invalid_target", "profile": profile,
                                "reason": "desired"})
                continue
            want = settings.clamped(desired)
            draining = bool(row.get("draining"))
            common = {"profile": profile, "desired": desired,
                      "pending": row.get("pending"), "ready": row.get("ready")}
            if want > current:
                if draining:
                    self.pool.end_drain(profile)
                    actions.append({"action": "drain_aborted",
                                    "profile": profile, "target": want})
                self._down_since.pop(profile, None)
                try:
                    self.scaler.scale(name, want)
                except Exception as exc:
                    self.log.warning("autoscaler scale up %s failed: %s",
                                     profile, type(exc).__name__)
                    actions.append({"action": "scale_failed", "profile": profile,
                                    "direction": "up", "from": current,
                                    "to": want, "reason": type(exc).__name__})
                    continue
                actions.append({"action": "scale_up", **common,
                                "from": current, "to": want})
                continue
            if want == current:
                if draining:
                    actions.extend(self._finish_drain(
                        profile, want, deployment, pods, live_by_profile))
                else:
                    self._down_since.pop(profile, None)
                    if pods is not None:
                        live = sorted(live_by_profile.get(profile, []))
                        retired = self.pool.reconcile_entries(profile, live)
                        if retired:
                            actions.append({"action": "entries_retired",
                                            "profile": profile,
                                            "count": retired})
                    actions.append({"action": "steady", **common,
                                    "replicas": current})
                continue
            # want < current
            if draining:
                if current != want:
                    try:
                        self.scaler.scale(name, want)
                    except Exception as exc:
                        self.log.warning("autoscaler resume scale down %s failed: %s",
                                         profile, type(exc).__name__)
                        actions.append({"action": "scale_failed",
                                        "profile": profile,
                                        "direction": "down",
                                        "from": current, "to": want,
                                        "reason": type(exc).__name__})
                        continue
                    actions.append({"action": "scale_down", **common,
                                    "from": current, "to": want})
                actions.extend(self._finish_drain(
                    profile, want, deployment, pods, live_by_profile))
                continue
            now = self.clock()
            state = self._down_since.get(profile)
            if settings.scale_down_delay > 0:
                if not state or state.get("target") != want:
                    self._down_since[profile] = {"target": want, "since": now}
                    actions.append({"action": "scale_down_delayed", **common,
                                    "replicas": current,
                                    "delay_remaining": settings.scale_down_delay})
                    continue
                elapsed = now - float(state.get("since") or now)
                if elapsed < settings.scale_down_delay:
                    actions.append({"action": "scale_down_delayed", **common,
                                    "replicas": current,
                                    "delay_remaining": round(
                                        settings.scale_down_delay - elapsed, 2)})
                    continue
            claimed = self.pool.claimed_count(profile)
            if claimed:
                actions.append({"action": "scale_down_deferred", **common,
                                "replicas": current, "reason": "inflight",
                                "claimed": claimed})
                continue
            drain = self.pool.begin_drain(profile)
            if not drain.get("started"):
                if drain.get("reason") == "inflight":
                    actions.append({"action": "scale_down_deferred", **common,
                                    "replicas": current, "reason": "inflight",
                                    "claimed": drain.get("claimed", 0)})
                else:
                    actions.append({"action": "invalid_target",
                                    "profile": profile,
                                    "reason": drain.get("reason")})
                    self._down_since.pop(profile, None)
                continue
            actions.append({"action": "drain_started", **common,
                            "replicas": current, "target": want})
            try:
                self.scaler.scale(name, want)
            except Exception as exc:
                self.log.warning("autoscaler scale down %s failed: %s",
                                 profile, type(exc).__name__)
                actions.append({"action": "scale_failed", "profile": profile,
                                "direction": "down", "from": current,
                                "to": want, "reason": type(exc).__name__})
                # Keep draining=true; next pass retries the scale-down.
                continue
            actions.append({"action": "scale_down", **common,
                            "from": current, "to": want})
        return actions


class KubernetesPoolScaler:
    """Thin Kubernetes adapter for labeled pool Deployments and their Pods."""

    def __init__(self, namespace, apps=None, core=None):
        self.namespace = namespace
        self._apps = apps
        self._core = core

    def _clients(self):
        if self._apps is None or self._core is None:
            from kubernetes import client, config as k8s_config

            k8s_config.load_incluster_config()
            if self._apps is None:
                self._apps = client.AppsV1Api()
            if self._core is None:
                self._core = client.CoreV1Api()
        return self._apps, self._core

    @staticmethod
    def _container_env(container):
        values = {}
        for item in (getattr(container, "env", None) or []):
            if getattr(item, "name", None) and getattr(item, "value", None) is not None:
                values[item.name] = item.value
        return values

    def list_deployments(self):
        apps, _ = self._clients()
        items = apps.list_namespaced_deployment(
            self.namespace, label_selector=MANAGED_SELECTOR).items
        out = []
        for deployment in items:
            labels = deployment.metadata.labels or {}
            container = next(
                (c for c in (deployment.spec.template.spec.containers or [])
                 if c.name == "runner"), None)
            env = self._container_env(container) if container else {}
            profile = (labels.get(PROFILE_LABEL)
                       or env.get(PROFILE_ENV) or "default")
            replicas = deployment.spec.replicas
            out.append({
                "name": deployment.metadata.name,
                "profile": str(profile),
                "replicas": int(replicas if replicas is not None else 0),
                "labels": dict(labels),
                "env": env,
            })
        return out

    def list_pods(self):
        _, core = self._clients()
        items = core.list_namespaced_pod(
            self.namespace, label_selector=MANAGED_SELECTOR).items
        out = []
        for pod in items:
            labels = pod.metadata.labels or {}
            out.append({
                "name": pod.metadata.name,
                "profile": str(labels.get(PROFILE_LABEL) or "default"),
                "deleting": bool(pod.metadata.deletion_timestamp),
            })
        return out

    def scale(self, name, replicas):
        apps, _ = self._clients()
        apps.patch_namespaced_deployment(
            name, self.namespace, {"spec": {"replicas": int(replicas)}})


def loop(ledger):
    scaler = None
    controller = None
    pool = container_pool.ContainerPool(ledger)
    while True:
        try:
            settings = AutoscaleSettings.from_config()
            if not settings.enabled:
                cleared = pool.clear_draining()
                if cleared:
                    log.info("container pool autoscaler disabled; cleared draining=%s",
                             cleared)
            else:
                if scaler is None:
                    scaler = KubernetesPoolScaler(settings.namespace)
                if controller is None:
                    controller = ContainerPoolAutoscaler(ledger, scaler)
                for action in controller.reconcile_once(settings):
                    if action.get("action") != "steady":
                        log.info("container pool autoscaler %s",
                                 json.dumps(action, sort_keys=True, default=str))
        except Exception:
            log.exception("container pool autoscaler pass failed")
        time.sleep(max(1, getattr(
            config, "CONTAINER_POOL_AUTOSCALE_INTERVAL_SECONDS", 5)))
