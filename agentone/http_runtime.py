"""BYO image runtime: a fixed image exposing /healthz and POST /v1/turns.

Only Container is supported in this batch.  The image owns its loop, uses the
platform runtime/data APIs with a short-lived workload token, and must not
receive provider keys or host credentials.  The platform starts one Pod per
turn, waits for readiness, sends the turn, and verifies the product Turn state.
"""
import json
import time
import urllib.error
import urllib.request

from . import config
from .runtime import (ContainerRuntime, RECOVERY_CREDENTIAL_PATH,
                      RECOVERY_CREDENTIAL_VOLUME, _data_env, _proxy_env)


class HttpContainerRuntime(ContainerRuntime):
    kind = 'container'

    def __init__(self, namespace=None, ledger=None):
        super().__init__(namespace=namespace, image=None, ledger=ledger)
        self._specs = {}

    def _name(self, job_id):
        return 'agentone-byoimage-' + job_id.replace('-', '')[:16]

    def create(self, job_id, tenant, spec):
        from kubernetes import client as kc

        image = spec.get('image')
        if not image:
            raise RuntimeError('BYO image reference missing')
        labels = self._labels(job_id, tenant, spec.get('fence'))
        labels['agentone.io/kind'] = 'byo_image'
        pod_name = self._name(job_id)
        recovery_credential = bool(
            spec.get('data_token') and spec.get('kind') == 'byo_image_turn'
            and spec.get('fence') is not None)
        volumes = mounts = None
        if recovery_credential:
            volumes = [kc.V1Volume(
                name=RECOVERY_CREDENTIAL_VOLUME,
                secret=kc.V1SecretVolumeSource(
                    secret_name=pod_name + '-recovery', optional=True,
                    default_mode=0o400))]
            mounts = [kc.V1VolumeMount(
                name=RECOVERY_CREDENTIAL_VOLUME, mount_path=RECOVERY_CREDENTIAL_PATH,
                read_only=True)]
        body = kc.V1Pod(
            metadata=kc.V1ObjectMeta(name=pod_name, labels=labels),
            spec=kc.V1PodSpec(
                restart_policy='Never',
                automount_service_account_token=False,
                enable_service_links=False,
                volumes=volumes,
                active_deadline_seconds=config.TASK_TIMEOUT_SECONDS + 120,
                image_pull_secrets=(
                    [kc.V1LocalObjectReference(name=config.REGISTRY_PULL_SECRET)]
                    if config.REGISTRY_PULL_SECRET
                    and image.startswith(config.REGISTRY_HOST + '/') else None),
                tolerations=[
                    kc.V1Toleration(key='node-role.kubernetes.io/control-plane',
                                    operator='Exists', effect='NoSchedule'),
                    kc.V1Toleration(key='cube.tencent.com/control',
                                    operator='Exists', effect='NoSchedule'),
                ],
                containers=[kc.V1Container(
                    name='agent',
                    image=image,
                    # Catalog images come from the platform registry (pull with
                    # the tenant puller); legacy allowlist images are
                    # pre-imported and must never be pulled.
                    image_pull_policy=('IfNotPresent'
                                       if image.startswith(config.REGISTRY_HOST + '/')
                                       else 'Never'),
                    ports=[kc.V1ContainerPort(container_port=8080)],
                    volume_mounts=mounts,
                    env=[kc.V1EnvVar(name=k, value=v)
                         for k, v in {**_proxy_env(),
                                      **_data_env(spec),
                                      **({'AGENTONE_RECOVERY_TOKEN_FILE':
                                          RECOVERY_CREDENTIAL_PATH + '/token'}
                                         if recovery_credential else {}),
                                      'AGENTONE_TURN_ID': str(spec.get('turn_id') or ''),
                                      'AGENTONE_SESSION_ID': str(spec.get('session_id') or ''),
                                      }.items()],
                    readiness_probe=kc.V1Probe(
                        http_get=kc.V1HTTPGetAction(path='/healthz', port=8080),
                        initial_delay_seconds=2, period_seconds=2,
                        failure_threshold=30),
                    resources=kc.V1ResourceRequirements(
                        requests={'cpu': '100m', 'memory': '128Mi'},
                        limits={'cpu': '1', 'memory': '512Mi'}),
                )],
            ),
        )
        try:
            self._core.create_namespaced_pod(self.namespace, body)
        except Exception as exc:
            if getattr(exc, 'status', None) != 409:
                raise
        self._specs[self._name(job_id)] = dict(spec)
        deadline = time.time() + 90
        while time.time() < deadline:
            pod = self._core.read_namespaced_pod(pod_name, self.namespace)
            ready = any(cond.type == 'Ready' and cond.status == 'True'
                        for cond in (pod.status.conditions or []))
            if ready and pod.status.pod_ip:
                digest = str(spec.get('image_digest') or '').lower()
                statuses = pod.status.container_statuses or []
                image_id = (statuses[0].image_id or '') if statuses else ''
                if digest and digest not in image_id.lower():
                    try:
                        self._core.delete_namespaced_pod(pod_name, self.namespace)
                    except Exception:
                        pass
                    raise RuntimeError('BYO image digest mismatch: %s' % image_id)
                return self._name(job_id)
            if pod.status.phase in ('Failed', 'Succeeded'):
                raise RuntimeError('BYO image Pod ended before ready: %s'
                                   % pod.status.phase)
            time.sleep(2)
        raise RuntimeError('BYO image readiness timeout')

    def run(self, ref, command, timeout=None):
        timeout = timeout or config.TASK_TIMEOUT_SECONDS
        pod = self._core.read_namespaced_pod(ref, self.namespace)
        ip = pod.status.pod_ip
        if not ip:
            return {'exit_code': -1, 'stdout': '', 'stderr': 'pod has no IP'}
        spec = self._specs.get(ref) or {}
        body = json.dumps({'turn_id': spec.get('turn_id'),
                           'session_id': spec.get('session_id'),
                           'version_id': spec.get('version_id')}).encode()
        req = urllib.request.Request(
            'http://%s:8080/v1/turns' % ip, data=body, method='POST',
            headers={'Content-Type': 'application/json'})
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as response:
                raw = response.read(65536)
                return {'exit_code': 0, 'stdout': raw.decode(errors='replace'),
                        'stderr': '', 'result': {'byo_image': True}}
        except urllib.error.HTTPError as exc:
            return {'exit_code': -1, 'stdout': '',
                    'stderr': 'BYO image HTTP %s' % exc.code}
        except Exception as exc:
            return {'exit_code': -1, 'stdout': '',
                    'stderr': 'BYO image call failed: %s' % str(exc)[:200]}

    def cancel(self, ref, turn_id=None):
        """Signal cooperative cancel to the customer loop (best effort)."""
        if not turn_id:
            return
        try:
            pod = self._core.read_namespaced_pod(ref, self.namespace)
        except Exception:
            return
        ip = pod.status.pod_ip
        if not ip:
            return
        req = urllib.request.Request(
            'http://%s:8080/v1/turns/%s/cancel' % (ip, turn_id),
            data=b'{}', method='POST',
            headers={'Content-Type': 'application/json'})
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
            opener.open(req, timeout=5).read(4096)
        except Exception:
            pass

    def inspect(self, ref):
        try:
            pod = self._core.read_namespaced_pod(ref, self.namespace)
        except Exception as exc:
            if getattr(exc, 'status', 0) == 404:
                return {'status': 'missing'}
            return {'status': 'unknown'}
        phase = pod.status.phase
        if phase == 'Running':
            return {'status': 'alive'}
        if phase in ('Succeeded', 'Failed'):
            return {'status': 'completed'}
        return {'status': 'unknown'}

    def delete(self, ref):
        try:
            self._core.delete_namespaced_pod(ref, self.namespace)
        except Exception as exc:
            if getattr(exc, 'status', 0) != 404:
                raise
        self._specs.pop(ref, None)

    def find_by_job(self, job_id):
        name = self._name(job_id)
        try:
            self._core.read_namespaced_pod(name, self.namespace)
            return name
        except Exception:
            return None

    def list_managed(self):
        now = time.time()
        try:
            pods = self._core.list_namespaced_pod(
                self.namespace, label_selector='agentone.io/managed=true')
        except Exception:
            return []
        out = []
        for pod in pods.items:
            labels = pod.metadata.labels or {}
            if labels.get('agentone.io/kind') != 'byo_image':
                continue
            started = pod.metadata.creation_timestamp
            out.append((labels.get('agentone.io/job'), pod.metadata.name,
                        now - started.timestamp() if started else 0,
                        labels.get('agentone.io/fence')))
        return out
