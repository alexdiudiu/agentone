"""Runtime adapters: Kubernetes Container and CubeSandbox microVM.

Both expose the same small contract used by worker/reconciler:

    create(job_id, tenant, spec) -> runtime_ref
    run(ref, command, timeout)   -> {"exit_code", "stdout", "stderr"}
    observe(ref)                 -> True (alive) / False (gone) / None (unknown)
    delete(ref)                  -> bool
    find_by_job(job_id)          -> runtime_ref | None
    list_managed()               -> [(job_id, ref, age_seconds)]
"""

import logging
import time

from . import config

log = logging.getLogger("agentone.runtime")

RECOVERY_CREDENTIAL_VOLUME = "recovery-credential"
RECOVERY_CREDENTIAL_PATH = "/var/run/agentone-recovery"
CUBE_RECOVERY_DIR = "/tmp/agentone-recovery"


def _truncate(text, limit=None):
    text = text or ""
    limit = limit or config.MAX_OUTPUT_BYTES
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]"


VM_CONSOLE_DONE = "AGENTONE_DONE"


def _proxy_env(microvm=False):
    """Environment handed to every workload so its only egress is the
    allow-listing proxy.  Both cases are set because tooling is inconsistent."""
    url = config.EGRESS_PROXY_MICROVM if microvm else config.EGRESS_PROXY
    return {
        "HTTP_PROXY": url,
        "HTTPS_PROXY": url,
        "http_proxy": url,
        "https_proxy": url,
        "NO_PROXY": config.EGRESS_NO_PROXY,
        "no_proxy": config.EGRESS_NO_PROXY,
    }


def vpc_mac(agent_id):
    """Deterministic, locally administered unicast MAC for a VM's VPC NIC."""
    import hashlib

    digest = hashlib.sha256(("agentone-vpc:" + str(agent_id)).encode()).digest()
    return "52:54:%02x:%02x:%02x:%02x" % tuple(digest[:4])


def vm_netplan(mac, ip, cidr, gateway=None):
    """netplan stanza binding the VPC guest NIC by MAC to a static address."""
    import ipaddress

    prefix = ipaddress.ip_network(cidr).prefixlen
    lines = [
        "network:",
        "  version: 2",
        "  ethernets:",
        "    vpc0:",
        "      match:",
        '        macaddress: "%s"' % mac,
        "      dhcp4: false",
        "      dhcp6: false",
        '      addresses: ["%s/%d"]' % (ip, prefix),
        "      routes:",
        "        - to: %s" % cidr,
        "          scope: link",
        "      nameservers:",
        '        addresses: ["10.96.0.10"]',
    ]
    return "\n".join(lines) + "\n"


def _data_env(spec):
    """Short-lived data API credential injected into the workload."""
    token = spec.get("data_token")
    if not token:
        return {}
    return {
        "AGENTONE_DATA_URL": spec.get("data_url") or config.DATA_API_URL,
        "AGENTONE_DATA_TOKEN": token,
        "AGENTONE_DATA_PREFIX": spec.get("data_prefix") or "",
        "AGENTONE_DATA_RENEW_URL": (spec.get("data_url") or config.DATA_API_URL)
        + "/api/data/token",
        "AGENTONE_JOB_ID": str(spec.get("job_id") or ""),
    }


def _cube_data_env(spec):
    """Cube guest environment; agent turns get the control-plane delivery dir."""
    env = _data_env(spec)
    if env.get("AGENTONE_DATA_TOKEN") and spec.get("kind") == "agent_turn":
        env["AGENTONE_RECOVERY_DIR"] = CUBE_RECOVERY_DIR
    return env


def vm_user_data(name, command, vpc=None, data=None):
    """cloud-init that configures the optional VPC NIC, exports the egress
    proxy, runs the command, and writes its exit code + output to the data
    disk for the platform to read back."""
    import base64

    command_b64 = base64.b64encode(command.encode()).decode()
    env = dict(_proxy_env())
    env.update(data or {})
    proxy_export = " ".join("%s='%s'" % (k, v) for k, v in env.items())
    vpc_setup = ""
    if vpc:
        netplan_b64 = base64.b64encode(vm_netplan(
            vpc["mac"], vpc["ip"], vpc["cidr"]).encode()).decode()
        vpc_setup = (
            "echo '%s' | base64 -d > /etc/netplan/60-vpc.yaml; "
            "chmod 600 /etc/netplan/60-vpc.yaml; netplan apply; sleep 2; "
        ) % netplan_b64
    return (
        "#cloud-config\n"
        "hostname: %s\n"
        "runcmd:\n"
        "  - [ sh, -c, \"%sexport %s; "
        "echo '%s' | base64 -d | sh > /tmp/agentone.out 2>&1; "
        "rc=$?; (echo AGENTONE_EXIT:$rc; head -c 65536 /tmp/agentone.out) "
        "| dd of=/dev/vdb bs=4096 conv=notrunc; sync; "
        "echo %s > /dev/console\" ]\n"
    ) % (name, vpc_setup, proxy_export, command_b64, VM_CONSOLE_DONE)


class ContainerRuntime:
    kind = "container"

    def __init__(self, namespace=None, image=None, ledger=None):
        from kubernetes import client, config as k8s_config

        k8s_config.load_incluster_config()
        self._client = client
        self._core = client.CoreV1Api()
        self.namespace = namespace or config.RUNTIME_NAMESPACE
        self.image = image or config.CONTAINER_IMAGE
        self._ledger = ledger

    def _labels(self, job_id, tenant, fence=None):
        labels = {
            "agentone.io/managed": "true",
            "agentone.io/job": job_id,
            "agentone.io/tenant": tenant,
        }
        if fence is not None:
            labels["agentone.io/fence"] = str(fence)
        return labels

    def create(self, job_id, tenant, spec):
        V1Pod = self._client.V1Pod
        labels = self._labels(job_id, tenant, spec.get("fence"))
        annotations = {}
        if spec.get("vpc_id"):
            labels["agentone.io/vpc"] = str(spec["vpc_id"])
            annotations["k8s.v1.cni.cncf.io/networks"] = (
                "%s/vpc-%s" % (self.namespace, spec["vpc_id"]))
        if spec.get("affinity_session"):
            labels["agentone.io/affinity"] = str(spec["affinity_session"])
        if spec.get("agent_id"):
            labels["agentone.io/agent"] = str(spec["agent_id"])
        is_code_tool = spec.get("tool_kind") == "code"
        is_browser_tool = spec.get("tool_kind") == "browser"
        is_sandbox_tool = is_code_tool or is_browser_tool
        volumes = None
        mounts = None
        recovery_credential = bool(
            spec.get("data_token") and spec.get("kind") == "agent_turn"
            and spec.get("fence") is not None)
        pod_name = "agentone-task-" + job_id.replace("-", "")[:16]
        if is_sandbox_tool:
            volumes = [self._client.V1Volume(
                name="tmp", empty_dir=self._client.V1EmptyDirVolumeSource())]
            mounts = [self._client.V1VolumeMount(name="tmp", mount_path="/tmp")]
        if is_browser_tool:
            volumes.append(self._client.V1Volume(
                name="shm", empty_dir=self._client.V1EmptyDirVolumeSource()))
            mounts.append(self._client.V1VolumeMount(name="shm", mount_path="/dev/shm"))
        if recovery_credential:
            volumes = [*(volumes or []), self._client.V1Volume(
                name=RECOVERY_CREDENTIAL_VOLUME,
                secret=self._client.V1SecretVolumeSource(
                    secret_name=pod_name + "-recovery", optional=True,
                    default_mode=0o400))]
            mounts = [*(mounts or []), self._client.V1VolumeMount(
                name=RECOVERY_CREDENTIAL_VOLUME, mount_path=RECOVERY_CREDENTIAL_PATH,
                read_only=True)]
        body = V1Pod(
            metadata=self._client.V1ObjectMeta(
                name=pod_name,
                labels=labels,
                annotations=annotations or None,
            ),
            spec=self._client.V1PodSpec(
                restart_policy="Never",
                automount_service_account_token=False,
                enable_service_links=False,
                image_pull_secrets=(
                    [self._client.V1LocalObjectReference(
                        name=config.REGISTRY_PULL_SECRET)]
                    if config.REGISTRY_PULL_SECRET
                    and str(spec.get("image") or self.image).startswith(
                        config.REGISTRY_HOST + "/") else None),
                affinity=self._client.V1Affinity(
                    pod_anti_affinity=self._client.V1PodAntiAffinity(
                        preferred_during_scheduling_ignored_during_execution=[
                            self._client.V1WeightedPodAffinityTerm(
                                weight=100,
                                pod_affinity_term=self._client.V1PodAffinityTerm(
                                    label_selector=self._client.V1LabelSelector(
                                        match_labels={"agentone.io/managed": "true"}),
                                    topology_key="kubernetes.io/hostname"),
                            )
                        ]
                    )
                ),
                tolerations=[
                    self._client.V1Toleration(
                        key="node-role.kubernetes.io/control-plane",
                        operator="Exists", effect="NoSchedule"),
                    self._client.V1Toleration(
                        key="cube.tencent.com/control",
                        operator="Exists", effect="NoSchedule"),
                ],
                active_deadline_seconds=(
                    (int(spec.get("tool_timeout_seconds") or
                         (config.BROWSER_TOOL_TIMEOUT_SECONDS if is_browser_tool
                          else config.CODE_TOOL_TIMEOUT_SECONDS)) + 60)
                    if is_sandbox_tool
                    else int(spec.get("max_seconds") or config.TASK_TIMEOUT_SECONDS) + 60),
                volumes=volumes,
                containers=[
                    self._client.V1Container(
                        name="task",
                        image=spec.get("image") or self.image,
                        image_pull_policy=("Never" if is_browser_tool else None),
                        command=["sh", "-c", spec["command"]],
                        env=[
                            self._client.V1EnvVar(name=k, value=v)
                            for k, v in {**_proxy_env(), **_data_env(spec),
                                         **({"AGENTONE_RECOVERY_TOKEN_FILE": RECOVERY_CREDENTIAL_PATH + "/token"}
                                            if recovery_credential else {}),
                                         **((spec.get("browser_env") or {})
                                            if is_browser_tool else {})}.items()
                        ],
                        volume_mounts=mounts,
                        resources=self._client.V1ResourceRequirements(
                            requests=(
                                {"cpu": "300m", "memory": "512Mi"}
                                if is_browser_tool
                                else {
                                    "cpu": (spec.get("resources") or {}).get("cpu") or "100m",
                                    "memory": (spec.get("resources") or {}).get("memory") or "64Mi"}),
                            limits=(
                                {"cpu": "1", "memory": "1Gi"}
                                if is_browser_tool
                                else {
                                    "cpu": (spec.get("resources") or {}).get("cpu") or "1",
                                    "memory": (spec.get("resources") or {}).get("memory") or "512Mi"}),
                        ),
                        security_context=(
                            self._client.V1SecurityContext(
                                run_as_non_root=True,
                                run_as_user=65534,
                                run_as_group=65534,
                                allow_privilege_escalation=False,
                                read_only_root_filesystem=True,
                                capabilities=self._client.V1Capabilities(drop=["ALL"]),
                                seccomp_profile=self._client.V1SeccompProfile(
                                    type="RuntimeDefault"),
                            ) if is_sandbox_tool else None),
                    )
                ],
            ),
        )
        try:
            self._core.create_namespaced_pod(self.namespace, body)
        except Exception as exc:
            if getattr(exc, "status", None) != 409:
                raise
            # Deterministic name: a late create from an old worker collides.
            # Adopt only if the existing pod is provably the same job/tenant.
            pod = self._pod(body.metadata.name)
            labels = (pod.metadata.labels or {}) if pod else {}
            if (labels.get("agentone.io/job") == job_id
                    and labels.get("agentone.io/tenant") == tenant):
                return body.metadata.name
            raise RuntimeError("pod name collision with another job")
        return body.metadata.name

    def publish_recovery_credential(self, ref, job, token):
        """Deliver only through the existing runtime's private Secret mount."""
        pod = self._pod(ref)
        if not pod or pod.metadata.deletion_timestamp:
            return False
        labels = pod.metadata.labels or {}
        if (labels.get("agentone.io/job") != job["id"]
                or labels.get("agentone.io/tenant") != job["tenant"]):
            raise RuntimeError("recovery credential target does not match the job")
        name = ref + "-recovery"
        if not any(v.name == RECOVERY_CREDENTIAL_VOLUME and v.secret
                   and v.secret.secret_name == name for v in pod.spec.volumes or []):
            return False
        uid = pod.metadata.uid
        fence = int(job["fence_token"])
        owner = {"apiVersion": "v1", "kind": "Pod", "name": ref, "uid": uid}
        body = {"metadata": {"name": name, "ownerReferences": [owner],
                             "annotations": {"agentone.io/fence": str(fence)}},
                "stringData": {"token": token}}
        for _ in range(3):
            try:
                current = self._core.read_namespaced_secret(name, self.namespace)
            except Exception as exc:
                if getattr(exc, "status", None) != 404:
                    raise
                body["metadata"].pop("resourceVersion", None)
                try:
                    self._core.create_namespaced_secret(self.namespace, body)
                    return True
                except Exception as race:
                    if getattr(race, "status", None) != 409:
                        raise
                continue
            if not any(r.kind == "Pod" and r.uid == uid for r in current.metadata.owner_references or []):
                raise RuntimeError("recovery credential Secret belongs to another Pod")
            if int((current.metadata.annotations or {}).get("agentone.io/fence", -1)) >= fence:
                return True
            body["metadata"]["resourceVersion"] = current.metadata.resource_version
            try:
                self._core.patch_namespaced_secret(name, self.namespace, body)
                return True
            except Exception as race:
                if getattr(race, "status", None) != 409:
                    raise
        raise RuntimeError("recovery credential update conflicted")

    def _pod(self, ref):
        try:
            return self._core.read_namespaced_pod(ref, self.namespace)
        except Exception as exc:  # ApiException 404
            if getattr(exc, "status", None) == 404:
                return None
            raise

    def _pool_state(self, ref):
        """Pool Pod evidence from its runner heartbeat (no cluster RBAC)."""
        ledger = getattr(self, "_ledger", None)
        if ledger is None or not ref:
            return None
        try:
            from . import container_pool
            return container_pool.ContainerPool(ledger).pod_state(ref)
        except Exception:
            return None

    def inspect(self, ref):
        """missing | alive | completed | unknown (with exit_code/stdout)."""
        pool = self._pool_state(ref)
        if pool is not None:
            # Reusable pool Pods live outside the runtime namespace.  A fresh
            # runner heartbeat proves the assigned guest is still executing.
            if pool.get("state") == "CLAIMED" and pool.get("fresh"):
                return {"status": "alive"}
            return {"status": "completed"}
        try:
            pod = self._pod(ref)
        except Exception:
            return {"status": "unknown"}
        if pod is None:
            return {"status": "missing"}
        phase = pod.status.phase
        if phase in ("Pending", "Running"):
            return {"status": "alive"}
        if phase in ("Succeeded", "Failed"):
            code = -1
            for status in pod.status.container_statuses or []:
                terminated = status.state.terminated
                if terminated is not None:
                    code = terminated.exit_code
            return {"status": "completed", "exit_code": code,
                    "stdout": _truncate(self._logs(ref))}
        return {"status": "unknown"}

    def observe(self, ref):
        status = self.inspect(ref)["status"]
        if status == "alive":
            return True
        if status in ("missing", "completed"):
            return False
        return None

    def run(self, ref, command, timeout=None):
        deadline = time.time() + (timeout or config.TASK_TIMEOUT_SECONDS)
        while time.time() < deadline:
            pod = self._pod(ref)
            if pod is None:
                return {"exit_code": -1, "stdout": "", "stderr": "runtime disappeared"}
            phase = pod.status.phase
            if phase in ("Succeeded", "Failed"):
                stdout = self._logs(ref)
                code = -1
                for status in pod.status.container_statuses or []:
                    terminated = status.state.terminated
                    if terminated is not None:
                        code = terminated.exit_code
                return {"exit_code": code, "stdout": _truncate(stdout), "stderr": ""}
            time.sleep(config.CONTAINER_POLL_SECONDS)
        return {"exit_code": -1, "stdout": self._logs(ref),
                "stderr": "task timed out after %ss" % (timeout or config.TASK_TIMEOUT_SECONDS)}

    def _logs(self, ref):
        try:
            return self._core.read_namespaced_pod_log(ref, self.namespace, container="task")
        except Exception:
            return ""

    def logs(self, ref):
        return _truncate(self._logs(ref))

    def pause(self, ref):
        raise RuntimeError("container runtime does not support pause")

    def resume(self, ref):
        raise RuntimeError("container runtime does not support resume")

    def delete(self, ref):
        if self._pool_state(ref) is not None:
            # Reusable pool Pods are owned by their Deployment; releasing a
            # task returns the ledger obligation without destroying capacity.
            return True
        try:
            self._core.delete_namespaced_pod(
                ref, self.namespace,
                body=self._client.V1DeleteOptions(grace_period_seconds=0),
            )
            return True
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return True
            raise

    def find_by_job(self, job_id):
        try:
            pods = self._core.list_namespaced_pod(
                self.namespace,
                label_selector="agentone.io/managed=true,agentone.io/job=%s" % job_id,
            )
        except Exception:
            return None
        if not pods.items:
            return None
        # Deletion may still be in flight; prefer a live pod.
        for pod in pods.items:
            if pod.metadata.deletion_timestamp is None:
                return pod.metadata.name
        return pods.items[0].metadata.name

    def list_managed(self):
        now = time.time()
        try:
            pods = self._core.list_namespaced_pod(
                self.namespace, label_selector="agentone.io/managed=true"
            )
        except Exception:
            return []
        out = []
        for pod in pods.items:
            labels = pod.metadata.labels or {}
            job_id = labels.get("agentone.io/job")
            fence = labels.get("agentone.io/fence")
            started = pod.metadata.creation_timestamp
            age = now - started.timestamp() if started else 0
            out.append((job_id, pod.metadata.name, age, fence,
                        labels.get("agentone.io/kind")))
        return out


class CubeRuntime:
    kind = "cube"

    def __init__(self):
        from cubesandbox import Config, Sandbox

        self._Sandbox = Sandbox
        self._cfg = Config(
            api_url=config.CUBE_API_URL,
            sandbox_domain=config.CUBE_SANDBOX_DOMAIN,
            proxy_node_ip=config.CUBE_PROXY_NODE_IP,
            proxy_port=config.CUBE_PROXY_PORT,
        )
        # Data credentials are minted at create time; run() follows in the
        # same worker, so keeping them on the adapter is sufficient.
        self._data_envs = {}

    def template_fingerprint(self, template=None):
        import hashlib
        import json
        from cubesandbox import Template

        info = Template.get(template or config.CUBE_TEMPLATE_ID, config=self._cfg)
        if info.status not in ("READY", "PARTIALLY_READY"):
            raise RuntimeError("pool template is not ready")
        profile = {key: getattr(info, key, None) for key in (
            "template_id", "version", "image_info", "job_id",
            "cpu_count", "memory_mb", "create_request")}
        if isinstance(profile["create_request"], dict):
            profile["create_request"] = {
                key: value for key, value in profile["create_request"].items()
                if key not in ("requestID", "request_id")}
        return hashlib.sha256(json.dumps(profile, sort_keys=True, default=str).encode()).hexdigest()

    def create(self, job_id, tenant, spec):
        return self._create(job_id, tenant, spec, "agentone.job")

    def create_pool(self, job_id, tenant, spec):
        return self._create(job_id, tenant, spec, "agentone.pool_job")

    def _create(self, job_id, tenant, spec, identity_key):
        raw_network = spec.get("network")
        if isinstance(raw_network, dict) and raw_network:
            network = {
                "allow_internet_access": bool(
                    raw_network.get("allow_internet_access", True)),
                "allow_out": list(
                    raw_network.get("allow_out") or config.CUBE_EGRESS_ALLOW),
                "deny_out": list(
                    raw_network.get("deny_out") or ["0.0.0.0/0"]),
            }
        else:
            network = {
                "allow_internet_access": True,
                "allow_out": list(config.CUBE_EGRESS_ALLOW),
                "deny_out": ["0.0.0.0/0"],
            }
        metadata = {identity_key: job_id, "agentone.tenant": tenant,
                    "agentone.fence": str(spec.get("fence") or "")}
        if spec.get("pool_key"):
            metadata["agentone.pool_key"] = str(spec["pool_key"])
        if spec.get("template"):
            metadata["agentone.template"] = str(spec["template"])
        sandbox = self._Sandbox.create(
            template=spec.get("template") or config.CUBE_TEMPLATE_ID,
            config=self._cfg,
            timeout=config.TASK_TIMEOUT_SECONDS + 300,
            network=network,
            metadata=metadata,
        )
        self._data_envs[sandbox.sandbox_id] = _cube_data_env(spec)
        return sandbox.sandbox_id

    def bind(self, ref, spec):
        """Inject task credentials only after a pool guest is transferred."""
        self._data_envs[ref] = _cube_data_env(spec)

    def _connect(self, ref):
        from cubesandbox import SandboxNotFoundError

        try:
            return self._Sandbox.connect(ref, config=self._cfg)
        except SandboxNotFoundError:
            return None

    def run(self, ref, command, timeout=None):
        sandbox = self._connect(ref)
        if sandbox is None:
            return {"exit_code": -1, "stdout": "", "stderr": "sandbox not found"}
        try:
            envs = dict(_proxy_env(microvm=True))
            envs.update(self._data_envs.get(ref, {}))
            result = sandbox.commands.run(
                command,
                timeout=timeout or config.TASK_TIMEOUT_SECONDS,
                envs=envs,
            )
        except Exception as exc:
            return {"exit_code": -1, "stdout": "",
                    "stderr": "command failed: %s" % exc}
        return {
            "exit_code": getattr(result, "exit_code", -1),
            "stdout": _truncate(getattr(result, "stdout", "")),
            "stderr": _truncate(getattr(result, "stderr", "")),
        }

    def publish_recovery_credential(self, ref, job, token):
        """Deliver a replacement credential through Cube's control plane.

        The sandbox is looked up read-only (never resumed), its metadata must
        match the ledger-confirmed job/tenant (or a ledger-verified pool
        transfer), and credentials are written as per-fence files so a stale
        delivery can never replace a newer one.
        """
        import json
        import re

        from cubesandbox import SandboxNotFoundError

        fence = int(job["fence_token"])
        if not job.get("id") or not job.get("tenant"):
            raise RuntimeError("recovery credential requires job identity")
        if job.get("runtime_ref") is not None and job.get("runtime_ref") != ref:
            raise RuntimeError("recovery credential target does not match the job")
        sandbox = self._Sandbox({"sandboxID": ref}, config=self._cfg)
        try:
            info = sandbox.get_info()
        except SandboxNotFoundError:
            return False
        state = str(getattr(info, "state", "") or "").lower()
        if "running" not in state:
            return False
        meta = getattr(info, "metadata", None) or {}
        meta_tenant = meta.get("agentone.tenant")
        normal = (meta.get("agentone.job") == job["id"]
                  and meta_tenant == job["tenant"])
        pooled = (bool(meta.get("agentone.pool_job"))
                  and job.get("pool_transfer") == "cube"
                  and meta_tenant == "platform:warm-pool")
        if not (normal or pooled):
            raise RuntimeError("recovery credential target does not match the job")
        if getattr(info, "sandbox_id", None) and info.sandbox_id != ref:
            raise RuntimeError("recovery credential target does not match the job")
        # Monotonic fence: a stale delivery must not overwrite a newer one.
        try:
            entries = sandbox.files.list(CUBE_RECOVERY_DIR, user="root") or []
        except Exception:
            entries = []
        max_fence = None
        for entry in entries:
            if isinstance(entry, dict):
                name = entry.get("name") or entry.get("path") or ""
            else:
                name = str(entry)
            found = re.search(r"fence-(\d+)\.json$", str(name))
            if found:
                value = int(found.group(1))
                max_fence = value if max_fence is None else max(max_fence, value)
        if max_fence is not None and max_fence > fence:
            return True
        path = "%s/fence-%d.json" % (CUBE_RECOVERY_DIR, fence)
        body = json.dumps({"fence": fence, "job_id": job["id"], "token": token})
        try:
            sandbox.files.write(path, body, user="root")
        except Exception:
            sandbox.commands.run(
                "mkdir -p %s && chmod 700 %s" % (CUBE_RECOVERY_DIR, CUBE_RECOVERY_DIR),
                timeout=15)
            sandbox.files.write(path, body, user="root")
        return True

    def inspect(self, ref):
        """Cube cannot distinguish "exited" from "state unreadable": both are
        reported as unknown, so recovery fails conservatively instead of
        re-running a command that may already have produced side effects."""
        try:
            # connect() is a lifecycle mutation and may resume a paused guest.
            sandbox = self._Sandbox({"sandboxID": ref}, config=self._cfg)
            info = sandbox.get_info()
            state = str(getattr(info, "state", "") or "").lower()
        except Exception as exc:
            from cubesandbox import SandboxNotFoundError
            if isinstance(exc, SandboxNotFoundError):
                return {"status": "missing"}
            return {"status": "unknown"}
        if "running" in state or "paused" in state or "pausing" in state:
            return {"status": "alive"}
        if "unknown" in state or state == "":
            return {"status": "unknown"}
        return {"status": "completed"}

    def observe(self, ref):
        status = self.inspect(ref)["status"]
        if status == "alive":
            return True
        if status in ("missing", "completed"):
            return False
        return None

    def logs(self, ref):
        return ""

    def pause(self, ref):
        sandbox = self._connect(ref)
        if sandbox is None:
            raise RuntimeError("sandbox not found")
        sandbox.pause()

    def resume(self, ref):
        sandbox = self._connect(ref)
        if sandbox is None:
            raise RuntimeError("sandbox not found")
        sandbox.resume()

    def delete(self, ref):
        self._data_envs.pop(ref, None)
        sandbox = self._Sandbox({"sandboxID": ref}, config=self._cfg)
        try:
            sandbox.kill()
        except Exception as exc:
            from cubesandbox import SandboxNotFoundError
            if isinstance(exc, SandboxNotFoundError):
                return True
            raise
        # Cube acknowledges deletion before the guest necessarily disappears.
        # The ledger may close its release obligation only after absence.
        for _ in range(20):
            if self.inspect(ref).get("status") == "missing":
                return True
            time.sleep(.5)
        raise RuntimeError("Cube deletion is not yet confirmed")

    def find_by_job(self, job_id):
        try:
            items = self._Sandbox.list(config=self._cfg)
        except Exception:
            return None
        for item in items:
            meta = item.get("metadata") or {}
            if (meta.get("agentone.job") or meta.get("agentone.pool_job")) == job_id:
                return item.get("sandboxID") or item.get("sandbox_id")
        return None

    def find_all_by_job(self, job_id):
        """All Cube refs carrying this job's metadata (duplicate detection)."""
        try:
            items = self._Sandbox.list(config=self._cfg)
        except Exception:
            return []
        out = []
        for item in items:
            meta = item.get("metadata") or {}
            if (meta.get("agentone.job") or meta.get("agentone.pool_job")) == job_id:
                ref = item.get("sandboxID") or item.get("sandbox_id")
                if ref:
                    out.append(ref)
        return out

    def list_managed(self):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        try:
            items = self._Sandbox.list(config=self._cfg)
        except Exception:
            return []
        out = []
        for item in items:
            meta = item.get("metadata") or {}
            job_id = meta.get("agentone.job") or meta.get("agentone.pool_job")
            if not job_id:
                continue
            started = item.get("startedAt")
            age = 0
            if started:
                try:
                    parsed = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                    age = (now - parsed).total_seconds()
                except ValueError:
                    age = 0
            out.append((job_id, item.get("sandboxID") or item.get("sandbox_id"),
                        age, meta.get("agentone.fence")))
        return out


def get_runtime(kind, spec=None, ledger=None):
    spec = spec or {}
    if kind == "byo_image" or spec.get("kind") == "byo_image_turn":
        from .http_runtime import HttpContainerRuntime
        return HttpContainerRuntime(ledger=ledger)
    if kind == "cube":
        return CubeRuntime()
    if kind == "vm":
        return VmRuntime()
    return ContainerRuntime(image=spec.get("image"), ledger=ledger)


class VmRuntime:
    """KubeVirt VM adapter.

    Execution protocol (validated 2026-11-20):
      * root is a containerDisk (no per-task image import);
      * the command runs via cloud-init and its output + exit code are written
        to a Block-mode RBD data disk at offset 0;
      * the adapter stops the VM and reads the disk through a short-lived
        privileged pod.
    """

    kind = "vm"
    GROUP = "kubevirt.io"
    VERSION = "v1"
    ROOT_IMAGE = "quay.io/containerdisks/ubuntu:22.04"

    def __init__(self, namespace=None):
        from kubernetes import client, config as k8s_config

        k8s_config.load_incluster_config()
        self._client = client
        self._core = client.CoreV1Api()
        self._custom = client.CustomObjectsApi()
        self.namespace = namespace or config.RUNTIME_NAMESPACE

    # ---------------------------------------------------------------- helpers
    def _name(self, job_id):
        return "agentone-vm-" + job_id.replace("-", "")[:12]

    def _start(self, name, on):
        self._custom.patch_namespaced_custom_object(
            self.GROUP, self.VERSION, self.namespace, "virtualmachines", name,
            {"spec": {"runStrategy": "Always" if on else "Halted"}},
        )

    def _vmi_phase(self, name):
        try:
            vmi = self._custom.get_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace,
                "virtualmachineinstances", name)
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return None
            raise
        return (vmi.get("status") or {}).get("phase")

    def _vm_exists(self, name):
        try:
            self._custom.get_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace, "virtualmachines", name)
            return True
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return False
            raise

    def _console_done(self, ref):
        """True once the guest printed the completion marker on its serial
        console, which happens after the result was synced to the data disk."""
        prefix = "virt-launcher-%s-" % ref
        try:
            pods = self._core.list_namespaced_pod(
                self.namespace, label_selector="kubevirt.io=virt-launcher")
        except Exception:
            return False
        for pod in pods.items:
            if not (pod.metadata.name or "").startswith(prefix):
                continue
            names = [c.name for c in (pod.spec.containers or [])]
            if "guest-console-log" not in names:
                continue
            try:
                text = self._core.read_namespaced_pod_log(
                    pod.metadata.name, self.namespace,
                    container="guest-console-log", tail_lines=300,
                    _request_timeout=10)
            except Exception:
                return False
            return VM_CONSOLE_DONE in (text or "")
        return False

    def _job_labels(self, ref):
        """Carry the owning job's labels onto helper Pods for orphan sweeping."""
        try:
            item = self._custom.get_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace,
                "virtualmachines", ref, _request_timeout=10)
        except Exception:
            return {}
        labels = (item.get("metadata") or {}).get("labels") or {}
        return {key: labels[key] for key in
                ("agentone.io/job", "agentone.io/fence", "agentone.io/tenant")
                if labels.get(key)}

    def _read_block(self, pvc_name, labels=None):
        import base64 as _b64

        pod_name = pvc_name + "-reader"
        pod_labels = {"agentone.io/managed": "true", "agentone.io/kind": "vm-reader"}
        if labels:
            pod_labels.update(labels)
        V1Pod = self._client.V1Pod
        body = V1Pod(
            metadata=self._client.V1ObjectMeta(name=pod_name, labels=pod_labels),
            spec=self._client.V1PodSpec(
                restart_policy="Never",
                containers=[self._client.V1Container(
                    name="read",
                    image="docker.m.daocloud.io/library/busybox:1.37.0",
                    command=["sh", "-c",
                             "dd if=/dev/data bs=4096 count=24 2>/dev/null | base64 -w0"],
                    volume_devices=[self._client.V1VolumeDevice(
                        name="d", device_path="/dev/data")],
                )],
                volumes=[self._client.V1Volume(
                    name="d",
                    persistent_volume_claim=self._client.V1PersistentVolumeClaimVolumeSource(
                        claim_name=pvc_name))],
            ),
        )
        try:
            self._core.create_namespaced_pod(self.namespace, body,
                                             _request_timeout=15)
        except Exception as exc:
            if getattr(exc, "status", None) != 409:
                raise
        deadline = time.time() + 120
        raw = ""
        while time.time() < deadline:
            pod = self._core.read_namespaced_pod(pod_name, self.namespace,
                                                 _request_timeout=15)
            if pod.status.phase in ("Succeeded", "Failed"):
                raw = self._core.read_namespaced_pod_log(pod_name, self.namespace)
                break
            time.sleep(2)
        try:
            self._core.delete_namespaced_pod(pod_name, self.namespace,
                                             _request_timeout=15)
        except Exception:
            pass
        try:
            return _b64.b64decode(raw.strip()).split(b"\x00", 1)[0].decode(errors="replace")
        except Exception:
            return ""

    # ---------------------------------------------------------------- contract
    def create(self, job_id, tenant, spec):
        from kubernetes import client as kc

        name = self._name(job_id)
        pvc_name = name + "-data"
        labels = {"agentone.io/managed": "true", "agentone.io/job": job_id,
                  "agentone.io/tenant": tenant,
                  "agentone.io/fence": str(spec.get("fence", ""))}
        annotations = {}
        vpc = None
        if (spec.get("vpc_id") and spec.get("vpc_ip")
                and spec.get("vpc_mac") and spec.get("vpc_cidr")):
            vpc = {"id": str(spec["vpc_id"]), "ip": spec["vpc_ip"],
                   "cidr": spec["vpc_cidr"], "mac": spec["vpc_mac"]}
            labels["agentone.io/vpc"] = vpc["id"]
            if spec.get("agent_id"):
                labels["agentone.io/agent"] = str(spec["agent_id"])
            annotations["agentone.io/vpc-mac"] = vpc["mac"]
        # block data disk
        pvc = kc.V1PersistentVolumeClaim(
            metadata=kc.V1ObjectMeta(name=pvc_name, labels=labels),
            spec=kc.V1PersistentVolumeClaimSpec(
                access_modes=["ReadWriteOnce"],
                volume_mode="Block",
                storage_class_name="ceph-rbd",
                resources=kc.V1VolumeResourceRequirements(
                    requests={"storage": "1Gi"}),
            ),
        )
        self._core.create_namespaced_persistent_volume_claim(self.namespace, pvc)

        env_data = _data_env(spec)
        if spec.get("kind") == "agent_turn" and env_data.get("AGENTONE_DATA_TOKEN"):
            from . import runtime_credentials

            proof = runtime_credentials.runtime_proof(
                spec.get("tenant_id") or tenant, job_id, name)
            if proof:
                env_data["AGENTONE_REKEY_PROOF"] = proof
        user_data = vm_user_data(name, spec.get("command") or "", vpc=vpc,
                                 data=env_data)
        # KubeVirt caps inline userData at 2048 bytes; a VPC netplan plus the
        # egress/data environment exceeds that, so keep it in a Secret.
        ci_secret = name + "-cloudinit"
        secret_created = False
        try:
            self._core.create_namespaced_secret(self.namespace,
                kc.V1Secret(
                    metadata=kc.V1ObjectMeta(name=ci_secret,
                                             labels=labels),
                    string_data={"userdata": user_data}))
            secret_created = True
        except Exception as exc:
            if getattr(exc, "status", None) != 409:
                # The PVC was created moments ago; do not leave it behind when
                # this attempt never produced a VM.
                self._cleanup_partial(name, pvc_name, ci_secret, delete_pvc=True)
                raise
            self._core.patch_namespaced_secret(ci_secret, self.namespace,
                {"stringData": {"userdata": user_data}})

        vm = {
            "apiVersion": "kubevirt.io/v1",
            "kind": "VirtualMachine",
            "metadata": {"name": name, "namespace": self.namespace,
                         "labels": labels,
                         **({"annotations": annotations} if annotations else {})},
            "spec": {
                "runStrategy": "Halted",
                "template": {
                    "metadata": {"labels": labels,
                                 **({"annotations": annotations} if annotations else {})},
                    "spec": {
                        "tolerations": [
                            {"key": "cube.tencent.com/control", "operator": "Exists",
                             "effect": "NoSchedule"},
                            {"key": "node-role.kubernetes.io/control-plane",
                             "operator": "Exists", "effect": "NoSchedule"},
                        ],
                        "domain": {
                            "resources": {"requests": {"memory": "2Gi", "cpu": "2"}},
                            "devices": {
                                "disks": [
                                    {"name": "root", "disk": {"bus": "virtio"}},
                                    {"name": "data", "disk": {"bus": "virtio"}},
                                    {"name": "cloudinit", "disk": {"bus": "virtio"}},
                                ],
                                "interfaces": (
                                    [{"name": "default", "masquerade": {}}]
                                    + ([{"name": "vpc", "bridge": {},
                                         "macAddress": vpc["mac"]}] if vpc else [])
                                ),
                            },
                        },
                        "volumes": [
                            {"name": "root", "containerDisk": {"image": spec.get("image") or self.ROOT_IMAGE}},
                            {"name": "data", "persistentVolumeClaim": {"claimName": pvc_name}},
                            {"name": "cloudinit", "cloudInitNoCloud": {
                                "secretRef": {"name": ci_secret}}},
                        ],
                        "networks": (
                            [{"name": "default", "pod": {}}]
                            + ([{"name": "vpc", "multus": {
                                "networkName": "%s/vpc-%s-l2" % (
                                    self.namespace, vpc["id"])}}] if vpc else [])
                        ),
                    },
                },
            },
        }
        try:
            self._custom.create_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace, "virtualmachines", vm)
        except Exception:
            self._cleanup_partial(name, pvc_name, ci_secret,
                                  delete_pvc=True,
                                  delete_secret=secret_created)
            raise
        return name

    def _cleanup_partial(self, name, pvc_name, secret_name,
                         delete_pvc=False, delete_secret=False):
        """Remove resources from a failed create, unless the VM now exists.

        A concurrent/retried create can win the VM race; deleting its PVC or
        cloud-init Secret then would break a live runtime.
        """
        try:
            if self._vm_exists(name):
                return
        except Exception:
            return
        if delete_secret:
            try:
                self._core.delete_namespaced_secret(secret_name, self.namespace)
            except Exception:
                log.exception("partial cleanup: secret %s", secret_name)
        if delete_pvc:
            try:
                self._core.delete_namespaced_persistent_volume_claim(
                    pvc_name, self.namespace)
            except Exception:
                log.exception("partial cleanup: pvc %s", pvc_name)

    def run(self, ref, command, timeout=None):
        timeout = timeout or config.TASK_TIMEOUT_SECONDS
        deadline = time.time() + timeout
        try:
            self._start(ref, True)
            while time.time() < deadline:
                if self._vmi_phase(ref) == "Running":
                    break
                time.sleep(3)
            else:
                return {"exit_code": -1, "stdout": "", "stderr": "VM did not start"}
            # Stop as soon as cloud-init tells us the command ran.  The console
            # marker is emitted after the data disk was written, so this is a
            # completion signal, not a fixed sleep.  VM_BOOT_SECONDS remains the
            # fallback budget for images whose console we cannot read.  Agent
            # turns make several model calls and use the full task timeout.
            budget_seconds = config.VM_BOOT_SECONDS
            if "AGENTONE_DATA_URL" in command:
                budget_seconds = timeout
            budget = min(deadline, time.time() + budget_seconds)
            while time.time() < budget:
                if self._console_done(ref):
                    break
                time.sleep(4)
            self._start(ref, False)
            while time.time() < deadline and self._vmi_phase(ref) is not None:
                time.sleep(3)
        except Exception as exc:
            return {"exit_code": -1, "stdout": "", "stderr": "vm run failed: %s" % exc}
        text = self._read_block(ref + "-data", self._job_labels(ref))
        exit_code, out = -1, text
        if text.startswith("AGENTONE_EXIT:"):
            head, _, rest = text.partition("\n")
            try:
                exit_code = int(head.split(":", 1)[1])
            except ValueError:
                exit_code = -1
            out = rest
        return {"exit_code": exit_code, "stdout": _truncate(out), "stderr": ""}

    def inspect(self, ref):
        if not self._vm_exists(ref):
            return {"status": "missing"}
        try:
            phase = self._vmi_phase(ref)
        except Exception:
            return {"status": "unknown"}
        if phase in ("Running", "Scheduling", "Pending", "Migrating"):
            return {"status": "alive"}
        if phase is None:
            # VM exists but is stopped: the command may already have run.
            return {"status": "completed"}
        if phase in ("Succeeded",):
            return {"status": "completed"}
        return {"status": "unknown"}

    def logs(self, ref):
        return ""

    def pause(self, ref):
        self._start(ref, False)

    def resume(self, ref):
        self._start(ref, True)

    def delete(self, ref):
        try:
            self._custom.delete_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace, "virtualmachines", ref)
        except Exception as exc:
            if getattr(exc, "status", None) != 404:
                raise
        for deleter, resource in (
                (self._core.delete_namespaced_persistent_volume_claim, ref + "-data"),
                (self._core.delete_namespaced_secret, ref + "-cloudinit")):
            try:
                deleter(resource, self.namespace)
            except Exception as exc:
                if getattr(exc, "status", None) != 404:
                    raise
        return True

    def find_by_job(self, job_id):
        try:
            items = self._custom.list_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace, "virtualmachines",
                label_selector="agentone.io/managed=true,agentone.io/job=%s" % job_id)
        except Exception:
            return None
        for item in items.get("items", []):
            return item["metadata"]["name"]
        return None

    def list_managed(self):
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        try:
            items = self._custom.list_namespaced_custom_object(
                self.GROUP, self.VERSION, self.namespace, "virtualmachines",
                label_selector="agentone.io/managed=true")
        except Exception:
            return []
        out = []
        for item in items.get("items", []):
            meta = item.get("metadata", {})
            labels = meta.get("labels") or {}
            created = meta.get("creationTimestamp")
            age = 0
            if created:
                try:
                    parsed = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
                    age = (now - parsed).total_seconds()
                except ValueError:
                    age = 0
            out.append((labels.get("agentone.io/job"), meta.get("name"), age,
                        labels.get("agentone.io/fence")))
        return out
