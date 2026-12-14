"""Per-user workspace files on a CephFS RWX volume.

Operations run in a short-lived helper pod that mounts the user's volume; the
result is read back from the pod logs. This keeps the API stateless and avoids
giving the API process host filesystem access.
"""
import re
import uuid

from . import config

SAFE = re.compile(r"^[A-Za-z0-9._/-]+$")


class FileWorkspace:
    def __init__(self, namespace=None, storage_class=None):
        from kubernetes import client, config as k8s_config

        k8s_config.load_incluster_config()
        self._client = client
        self._core = client.CoreV1Api()
        self.namespace = namespace or config.RUNTIME_NAMESPACE
        self.storage_class = storage_class or config.FILES_STORAGE_CLASS

    def _pvc_name(self, user_id):
        return "agentone-files-" + user_id.replace("-", "")[:12]

    def _ensure_pvc(self, user_id):
        from kubernetes import client as kc

        name = self._pvc_name(user_id)
        body = kc.V1PersistentVolumeClaim(
            metadata=kc.V1ObjectMeta(name=name,
                                     labels={"agentone.io/managed": "true",
                                             "agentone.io/kind": "files"}),
            spec=kc.V1PersistentVolumeClaimSpec(
                access_modes=["ReadWriteMany"],
                storage_class_name=self.storage_class,
                resources=kc.V1VolumeResourceRequirements(requests={"storage": "1Gi"}),
            ),
        )
        try:
            self._core.create_namespaced_persistent_volume_claim(self.namespace, body)
        except Exception as exc:
            if getattr(exc, "status", None) != 409:
                raise
        return name

    @staticmethod
    def _check(path):
        path = (path or "").lstrip("/")
        if ".." in path.split("/") or not SAFE.match(path):
            raise ValueError("invalid path")
        return path

    def _run(self, user_id, command, env=None):
        from kubernetes import client as kc

        pvc = self._ensure_pvc(user_id)
        name = "agentone-files-op-" + uuid.uuid4().hex[:8]
        body = kc.V1Pod(
            metadata=kc.V1ObjectMeta(
                name=name,
                labels={"agentone.io/managed": "true", "agentone.io/kind": "files"}),
            spec=kc.V1PodSpec(
                restart_policy="Never",
                automount_service_account_token=False,
                enable_service_links=False,
                tolerations=[
                    kc.V1Toleration(key="cube.tencent.com/control",
                                    operator="Exists", effect="NoSchedule"),
                    kc.V1Toleration(key="node-role.kubernetes.io/control-plane",
                                    operator="Exists", effect="NoSchedule"),
                ],
                containers=[kc.V1Container(
                    name="op",
                    image="docker.m.daocloud.io/library/busybox:1.37.0",
                    command=["sh", "-c", command],
                    env=[kc.V1EnvVar(name=k, value=v) for k, v in (env or {}).items()],
                    resources=kc.V1ResourceRequirements(
                        requests={"cpu": "50m", "memory": "32Mi"},
                        limits={"cpu": "200m", "memory": "128Mi"}),
                    volume_mounts=[kc.V1VolumeMount(name="f", mount_path="/files")],
                )],
                volumes=[kc.V1Volume(
                    name="f",
                    persistent_volume_claim=kc.V1PersistentVolumeClaimVolumeSource(
                        claim_name=pvc))],
            ),
        )
        self._core.create_namespaced_pod(self.namespace, body)
        deadline = __import__("time").time() + 120
        import time as _t
        while _t.time() < deadline:
            pod = self._core.read_namespaced_pod(name, self.namespace)
            if pod.status.phase in ("Succeeded", "Failed"):
                break
            _t.sleep(2)
        logs = self._core.read_namespaced_pod_log(name, self.namespace)
        try:
            self._core.delete_namespaced_pod(name, self.namespace)
        except Exception:
            pass
        return logs

    def list(self, user_id):
        return self._run(user_id, "ls -laR /files 2>/dev/null | head -200")

    def list_tree(self, user_id, path):
        """List only the authorized directory subtree."""
        path = self._check(path)
        return self._run(
            user_id,
            "cd /files && find %s -maxdepth 20 -print 2>/dev/null | head -500"
            % path)

    def read(self, user_id, path):
        path = self._check(path)
        return self._run(user_id, "cat /files/%s 2>&1 | head -c 524288" % path)

    def write(self, user_id, path, content):
        return self.write_copies(user_id, (path,), content)

    def write_copies(self, user_id, paths, content):
        """Write the same bytes to multiple paths with one mounted helper."""
        targets = ["/files/" + self._check(path) for path in paths]
        if not targets:
            raise ValueError("no file paths")
        raw = content if isinstance(content, bytes) else str(content).encode()
        if len(raw) > 524288:
            raise ValueError("file exceeds 512KB")
        import base64
        import shlex

        # Only signal success after every destination was written.
        command = (
            "set -e; for target in " + " ".join(map(shlex.quote, targets)) + "; do "
            'mkdir -p "$(dirname "$target")"; '
            """printf '%s' "$CONTENT" | base64 -d > "$target"; """
            "done; echo OK"
        )
        return self._run(user_id, command,
                         env={"CONTENT": base64.b64encode(raw).decode()})

    def delete(self, user_id, path):
        path = self._check(path)
        return self._run(user_id, "rm -rf /files/%s && echo OK" % path)
