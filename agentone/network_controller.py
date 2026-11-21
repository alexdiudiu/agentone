"""Trusted controller: PostgreSQL desired state -> netd ConfigMap -> node ACKs."""
import ipaddress
import json
import time

from . import config
from .vpc import VpcLedger, container_range
from provider.task_ledger import Ledger

NODES = ('ebn0001', 'ebn0002', 'ebn0003', 'hci0001')
NS = 'agentone-system'


def nad_config(vpc_id, vlan, cidr, gateway):
    start, end = container_range(cidr)
    return json.dumps({
        'cniVersion': '0.3.1',
        'name': 'vpc-' + vpc_id,
        'type': 'bridge',
        'bridge': 'br-vpc-%d' % vlan,
        'ipam': {'type': 'whereabouts', 'range': cidr,
                 'range_start': start, 'range_end': end, 'gateway': gateway},
    }, separators=(',', ':'))


def vm_nad_config(vpc_id, vlan):
    """L2-only attachment for KubeVirt: the guest owns a static address, so
    no IPAM may put a second address on the same bridge port."""
    return json.dumps({
        'cniVersion': '0.3.1',
        'name': 'vpc-%s-l2' % vpc_id,
        'type': 'bridge',
        'bridge': 'br-vpc-%d' % vlan,
        'ipam': {},
    }, separators=(',', ':'))


def _apply_nad(custom, name, cfg):
    args = ('k8s.cni.cncf.io', 'v1', config.RUNTIME_NAMESPACE,
            'network-attachment-definitions')
    try:
        existing = custom.get_namespaced_custom_object(*args, name)
    except Exception as exc:
        if getattr(exc, 'status', None) != 404:
            raise
        custom.create_namespaced_custom_object(*args, {
            'apiVersion': 'k8s.cni.cncf.io/v1',
            'kind': 'NetworkAttachmentDefinition',
            'metadata': {'name': name, 'namespace': config.RUNTIME_NAMESPACE},
            'spec': {'config': cfg},
        })
        return 'CREATED'
    if (existing.get('spec') or {}).get('config') != cfg:
        custom.patch_namespaced_custom_object(*args, name, {'spec': {'config': cfg}})
        return 'UPDATED'
    return 'UNCHANGED'


def ensure_nad(custom, item):
    container = _apply_nad(
        custom, 'vpc-' + item['id'],
        nad_config(item['id'], item['vlan'], item['cidr'],
                   item.get('gateway') or ''))
    vm = _apply_nad(custom, 'vpc-%s-l2' % item['id'],
                    vm_nad_config(item['id'], item['vlan']))
    if 'CREATED' in (container, vm):
        return 'CREATED'
    if 'UPDATED' in (container, vm):
        return 'UPDATED'
    return 'UNCHANGED'


def has_attachments(core, ledger, vpc_id):
    # Include terminating Pods: requesting deletion is not evidence of absence.
    for pod in core.list_namespaced_pod(config.RUNTIME_NAMESPACE).items:
        labels = pod.metadata.labels or {}
        if labels.get('agentone.io/vpc') == vpc_id:
            return True
        annotations = pod.metadata.annotations or {}
        for key in ('k8s.v1.cni.cncf.io/networks', 'k8s.v1.cni.cncf.io/network-status'):
            if 'vpc-' + vpc_id in annotations.get(key, ''):
                return True
    with ledger._tx() as con:
        rows = con.run("""SELECT id FROM ledger_jobs WHERE payload->>'vpc_id'=:v
                          AND (state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                               OR release_state IN ('PENDING','FAILED')) LIMIT 1""", v=vpc_id)
        return bool(rows)


def endpoint_networks(core, vpcs):
    """Map (vpc_id, agent_id) -> {mac, ip} for the VPC attachment.

    Containers get both from Multus network-status; a KubeVirt guest MAC is
    authoritative via annotation and its static address comes from the ledger.
    """
    ip_maps = {}

    def ledger_ip(vpc_id, agent):
        if vpc_id not in ip_maps:
            try:
                ip_maps[vpc_id] = vpcs.ip_map(vpc_id)
            except Exception:
                ip_maps[vpc_id] = {}
        return ip_maps[vpc_id].get(agent)

    out = {}
    for pod in core.list_namespaced_pod(config.RUNTIME_NAMESPACE).items:
        labels = pod.metadata.labels or {}
        vpc_id = labels.get('agentone.io/vpc')
        agent = labels.get('agentone.io/agent')
        if not vpc_id or not agent:
            continue
        annotations = pod.metadata.annotations or {}
        # KubeVirt guest MAC is set by the platform (interface.macAddress) and
        # does not appear in Multus network-status, which describes the pod
        # side of the bridge binding.  The annotation is authoritative.
        guest_mac = annotations.get('agentone.io/vpc-mac')
        if guest_mac:
            out[(vpc_id, agent)] = {
                'mac': str(guest_mac).lower(),
                'ip': ledger_ip(vpc_id, agent),
            }
            continue
        status = annotations.get('k8s.v1.cni.cncf.io/network-status')
        if not status:
            continue
        try:
            entries = json.loads(status)
        except (TypeError, ValueError):
            continue
        for entry in entries:
            if entry.get('name') == 'agentone-runtime/vpc-' + vpc_id and entry.get('mac'):
                ips = entry.get('ips') or []
                out[(vpc_id, agent)] = {
                    'mac': str(entry['mac']).lower(),
                    'ip': ips[0] if ips else None,
                }
    return out


def reconcile(core, custom, ledger, vpcs):
    desired = vpcs.desired()
    eps = endpoint_networks(core, vpcs)
    grants = {}
    for g in vpcs.grants_all():
        a = eps.get((g['vpc_id'], g['src_agent']))
        b = eps.get((g['vpc_id'], g['dst_agent']))
        if a and b:
            grants.setdefault(g['vpc_id'], []).append(
                {'src': a['mac'], 'dst': b['mac']})
    for item in desired:
        item['endpoints'] = sorted(
            (e for (v, a), e in eps.items() if v == item['id']),
            key=lambda e: e['mac'])
        item['grants'] = grants.get(item['id'], [])
    core.patch_namespaced_config_map('agentone-network-desired', NS,
                                    {'data': {'vpcs': json.dumps(desired)}})
    by_id = {item['id']: item for item in desired}
    for node in NODES:
        try:
            report = core.read_namespaced_config_map('agentone-network-' + node, NS)
        except Exception as exc:
            if getattr(exc, 'status', None) == 404:
                continue
            raise
        data = json.loads((report.data or {}).get('status', '{}'))
        observed = data.get('observed_at', 0)
        if data.get('node') != node or not -5 <= time.time() - observed <= 20:
            continue
        for item in data.get('vpcs', []):
            want = by_id.get(item['id'])
            if want and item['generation'] == want['generation']:
                vpcs.record_node_status(item['id'], node, item['generation'], item['phase'])
    for item in desired:
        if item['state'] == 'ACTIVE':
            ensure_nad(custom, item)
            continue
        for name in ('vpc-' + item['id'], 'vpc-%s-l2' % item['id']):
            try:
                custom.delete_namespaced_custom_object('k8s.cni.cncf.io', 'v1',
                    config.RUNTIME_NAMESPACE, 'network-attachment-definitions', name)
            except Exception as exc:
                if getattr(exc, 'status', None) != 404:
                    raise
        if not has_attachments(core, ledger, item['id']):
            vpcs.finish_release(item['id'], item['generation'], attachments_absent=True)


def main():
    from kubernetes import client, config as kconfig
    kconfig.load_incluster_config()
    core, custom = client.CoreV1Api(), client.CustomObjectsApi()
    ledger = Ledger(config.DB_DSN)
    vpcs = VpcLedger(ledger)
    vpcs.init()
    while True:
        try:
            # Serializes controller passes, including during rolling updates.
            con = ledger._connect()
            try:
                if con.run('SELECT pg_try_advisory_lock(7422)')[0][0]:
                    reconcile(core, custom, ledger, vpcs)
            finally:
                con.close()
        except Exception as exc:
            print('NETWORK_CONTROLLER_ERROR', type(exc).__name__, str(exc)[:500], flush=True)
        time.sleep(5)


if __name__ == '__main__':
    main()
