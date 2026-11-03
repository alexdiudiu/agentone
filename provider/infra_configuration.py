"""Server-owned profiles for the existing local adapters; no client endpoints."""
import hashlib
import json

from .adapter import IMAGE
from .cube import CUBE_IMAGE, FINGERPRINT
from .vm import BASE_HASH, VM_MEMORY_MB

EXTRA_PROFILES=[]

def catalog():
    profiles = []
    for kind, image, cpu, memory, network in [
        ('container', IMAGE.rsplit('@', 1)[1], 1, 512, 'none'),
        ('microvm', CUBE_IMAGE.rsplit('@', 1)[1], 2, 2000, 'restricted'),
        ('vm', 'sha256:' + BASE_HASH, 1, VM_MEMORY_MB, 'none'),
    ]:
        profiles.append({'name': 'legacy-' + kind, 'version': '1', 'runtime_kind': kind, 'purpose': 'agent',
                         'image_digest': image, 'profile_ref': 'legacy-' + kind + '-v1',
                         'network_policy': network, 'cpu': cpu, 'memory_mb': memory})
    return {'config_ref': 'local-lab', 'adapter': 'local-sandbox-v1', 'runtime_kinds': ['container', 'microvm', 'vm'], 'profiles': profiles+[dict(p) for p in EXTRA_PROFILES]}


def configuration_hash():
    # Include the actual pinned Cube spec as well as its image digest.
    return hashlib.sha256(json.dumps({'catalog': catalog(), 'cube_fingerprint': FINGERPRINT}, sort_keys=True).encode()).hexdigest()


def match_provider(provider):
    if provider['config_ref'] != 'local-lab' or provider['adapter'] != 'local-sandbox-v1':
        raise ValueError('CONFIGURATION_NOT_FOUND')
    if not set(provider['runtime_kinds']) <= set(catalog()['runtime_kinds']):
        raise ValueError('CONFIGURATION_MISMATCH')


def match_template(template):
    profile = next((p for p in catalog()['profiles'] if p['profile_ref'] == template['profile_ref']), None)
    # Name/version identify the immutable registry record, not the server profile.
    fields = ('runtime_kind', 'purpose', 'image_digest', 'profile_ref', 'network_policy', 'cpu', 'memory_mb')
    if profile is None or any(template[f] != profile[f] for f in fields):
        raise ValueError('TEMPLATE_CONFIGURATION_MISMATCH')


class LocalProbe:
    def __init__(self, root):
        self.root = root

    def __call__(self, kinds):
        result = {}
        for kind in kinds:
            try:
                if kind == 'container':
                    from .adapter import DockerAdapter
                    adapter = DockerAdapter()
                    try:
                        if not adapter.client.ping():
                            raise ValueError('Daemon unavailable')
                        adapter.client.images.get(IMAGE)
                        count = len(adapter.list_managed())
                    finally:
                        adapter.client.close()
                elif kind == 'microvm':
                    from .cube import CubeAdapter
                    adapter = CubeAdapter(self.root)
                    adapter.template()
                    count = len(adapter.list_managed())
                elif kind == 'vm':
                    from .vm import VMAdapter
                    adapter = VMAdapter()
                    capabilities = adapter.request('capabilities')
                    if capabilities.get('image_sha256') != BASE_HASH:
                        raise ValueError('VM image mismatch')
                    count = len(adapter.list_managed())
                else:
                    raise ValueError('Unsupported runtime')
                result[kind] = {'ok': True, 'managed_instances': count}
            except Exception:
                # Never expose adapter exception bodies, paths, URLs or tokens.
                result[kind] = {'ok': False, 'error': 'PROBE_FAILED'}
        return result
