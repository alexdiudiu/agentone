"""Candidate isolated bridge boundary, not registered for user requests."""
import hashlib

from .adapter import LABEL, SCOPE

OPTIONS = {'com.docker.network.bridge.gateway_mode_ipv4': 'isolated'}


def network_name(row):
    return 'aone-browser-net-' + hashlib.sha256(row['id'].encode()).hexdigest()[:24]


def labels(row):
    return {LABEL: SCOPE, 'agentone.lease': row['id'],
            'agentone.execution': row['execution_id'], 'agentone.purpose': 'browser',
            'agentone.component': 'private-network'}


class BrowserNetwork:
    def __init__(self, client):
        import docker
        self.client = client
        self.docker = docker

    def owned(self, row):
        try:
            item = self.client.networks.get(network_name(row))
        except self.docker.errors.NotFound:
            return None
        item.reload()
        attrs = item.attrs
        if any(attrs.get('Labels', {}).get(k) != v for k, v in labels(row).items()):
            raise ValueError('Browser network ownership mismatch')
        if row.get('network_id') and row['network_id'] != item.id:
            raise ValueError('Browser network identity changed')
        return item

    def verify(self, item):
        item.reload()
        value = item.attrs
        if value.get('Driver') != 'bridge' or value.get('Internal') is not True or value.get('EnableIPv6') is not False:
            raise ValueError('Browser network isolation mismatch')
        if any(value.get('Options', {}).get(k) != v for k, v in OPTIONS.items()):
            raise ValueError('Browser network gateway mode mismatch')
        return item

    def create(self, row):
        # Caller must hold the composite resource operation lock. An uncertain
        # create is reconciled by its deterministic name, never retried here.
        if self.owned(row) is not None:
            raise ValueError('Browser network already exists; reconcile instead')
        item = self.client.networks.create(network_name(row), driver='bridge',
            internal=True, enable_ipv6=False, options=dict(OPTIONS),
            labels=labels(row), check_duplicate=True)
        observed = self.owned(row)
        if observed is None:
            raise ValueError('Browser network creation is not observable')
        self.verify(observed)
        if item.id != observed.id:
            raise ValueError('Browser network identity changed during creation')
        return item

    def destroy(self, row):
        item = self.owned(row)
        if item is not None:
            if item.attrs.get('Containers'):
                raise ValueError('Browser network still has endpoints')
            try:
                item.remove()
            except self.docker.errors.APIError:
                if self.owned(row) is not None:
                    raise
        return {'absent': self.owned(row) is None}
