"""Node-local VPC links. No database credentials; desired state comes from K8s.

Interfaces are tagged with an ownership alias. Only owned, empty bridges may
be removed. New VPC bridges deny L2 forwarding until endpoint policy exists.
"""
import ipaddress
import json
import os
import subprocess
import time
import uuid

NAMESPACE = 'agentone-system'


def host(*args, input=None):
    return subprocess.run(['chroot', '/host', *args], input=input, text=True,
                          capture_output=True, check=True, timeout=20).stdout


def links():
    return {x['ifname']: x for x in json.loads(host('/usr/sbin/ip', '-j', '-d', 'link', 'show'))}


def validate(item):
    identifier = str(uuid.UUID(item['id']))
    vlan = item['vlan']
    if type(vlan) is not int or not 200 <= vlan <= 1000:
        raise ValueError('VLAN outside reserved pool')
    cidr = ipaddress.ip_network(item['cidr'], strict=True)
    if cidr.prefixlen != 24 or not cidr.subnet_of(ipaddress.ip_network('10.64.0.0/12')):
        raise ValueError('invalid VPC CIDR')
    if type(item['generation']) is not int or item['generation'] < 1:
        raise ValueError('invalid generation')
    if item['state'] not in ('ACTIVE', 'RELEASING'):
        raise ValueError('invalid desired state')
    return identifier, vlan


def owned(link, owner):
    if link.get('ifalias') != owner:
        raise RuntimeError('interface ownership mismatch: ' + link['ifname'])


EBT = '/usr/sbin/ebtables-legacy'
BRIDGE = '/usr/sbin/bridge'
_CHAINS = {}
_NFT_CLEARED = False
_APPLIED = {}


def endpoint_pairs(policy):
    """Return ({mac: ip}, pairs-of-authorised-identities)."""
    by_mac = {}
    for entry in policy.get('endpoints') or []:
        if isinstance(entry, dict) and entry.get('mac'):
            mac = str(entry['mac']).lower()
            by_mac[mac] = str(entry['ip']) if entry.get('ip') else None
        elif entry:
            by_mac[str(entry).lower()] = None
    return by_mac


def fdb_bindings(bridge):
    """MAC -> bridge port, learned from the bridge FDB.

    The binding is what ties an identity (MAC/IP) to a physical ingress; a
    frame claiming that identity from any other port must not be accepted.
    """
    try:
        out = host(BRIDGE, 'fdb', 'show', 'br', bridge)
    except Exception:
        return {}
    out_map = {}
    for line in out.splitlines():
        parts = line.split()
        if 'dev' not in parts or not parts:
            continue
        mac = parts[0].lower()
        port = parts[parts.index('dev') + 1]
        if port == bridge or 'self' in parts:
            continue
        out_map[mac] = port
    return out_map


def forward_jumps():
    """bridge name -> chain name for our FORWARD jumps."""
    try:
        out = host(EBT, '-L', 'FORWARD', '--Lx')
    except Exception:
        return {}
    jumps = {}
    for line in out.splitlines():
        if '--logical-in' not in line or '-j' not in line:
            continue
        parts = line.split()
        bridge = parts[parts.index('--logical-in') + 1]
        chain = parts[parts.index('-j') + 1]
        jumps[bridge] = chain
    return jumps


def ebtables_rules(policy, bindings):
    """Fail-closed per-VPC L2 rules.

    Every accept requires a learned ingress binding, so an identity cannot be
    used from a different port (including the VLAN uplink for remote
    endpoints).  MAC and IP are matched together; ARP sender MAC/IP are
    matched too.  Anything not explicitly accepted is dropped, including IPv6.
    """
    by_mac = endpoint_pairs(policy)
    rules = []
    for mac, ip in sorted(by_mac.items()):
        bound = bindings.get(mac)
        if not bound or not ip:
            continue
        rules.append(['-p', 'ARP', '-i', bound, '-s', mac,
                      '--arp-mac-src', mac, '--arp-ip-src', ip,
                      '-j', 'ACCEPT'])
    for grant in policy.get('grants') or []:
        src, dst = grant.get('src'), grant.get('dst')
        if not src or not dst:
            continue
        for a, b in ((str(src).lower(), str(dst).lower()),
                     (str(dst).lower(), str(src).lower())):
            a_ip, b_ip = by_mac.get(a), by_mac.get(b)
            bound = bindings.get(a)
            if not a_ip or not b_ip or not bound:
                continue
            rules.append(['-p', 'IPv4', '-i', bound, '-s', a,
                          '--ip-src', a_ip, '-d', b, '--ip-dst', b_ip,
                          '-j', 'ACCEPT'])
    rules.append(['-j', 'DROP'])
    return rules


def apply_bridge_policy(bridge, vlan, policy, bindings, jumps=None):
    """Swap in a new generation chain atomically for this bridge.

    The new chain is fully populated before its jump is inserted at position
    one, so there is never a moment where the bridge forwards without a
    default drop.  The chain is keyed by --logical-in <bridge>, which also
    covers ports that appear after this call.
    """
    import hashlib
    rules = ebtables_rules(policy, bindings)
    digest = hashlib.sha256(json.dumps(rules).encode()).hexdigest()
    state = _CHAINS.get(bridge)
    if state and state['digest'] == digest:
        if jumps is None or jumps.get(bridge) == state['chain']:
            return
    if jumps is None:
        jumps = forward_jumps()
    chain = 'AONE%sg%d' % (vlan, time.time_ns() % 10**9)
    host(EBT, '-N', chain)
    for rule in rules:
        host(EBT, '-A', chain, *rule)
    host(EBT, '-I', 'FORWARD', '1', '--logical-in', bridge, '-j', chain)
    old = jumps.get(bridge)
    if old and old != chain:
        try:
            host(EBT, '-D', 'FORWARD', '--logical-in', bridge, '-j', old)
        except subprocess.CalledProcessError:
            pass
        try:
            host(EBT, '-F', old)
            host(EBT, '-X', old)
        except subprocess.CalledProcessError:
            pass
    _CHAINS[bridge] = {'digest': digest, 'chain': chain}


def clear_policy(bridge):
    jump = forward_jumps().get(bridge)
    if jump:
        try:
            host(EBT, '-D', 'FORWARD', '--logical-in', bridge, '-j', jump)
        except subprocess.CalledProcessError:
            pass
        for action in ('-F', '-X'):
            try:
                host(EBT, action, jump)
            except subprocess.CalledProcessError:
                pass
    _CHAINS.pop(bridge, None)


def deny_bridges(names, current=None, policies=None, bindings=None):
    current = current if current is not None else links()
    policies = policies or {}
    bindings = bindings or {}
    jumps = forward_jumps()
    for name in sorted(names):
        policy = policies[name]
        # Without endpoints the chain is a single DROP; no FDB needed.
        bound = bindings.get(name, {}) if policy.get('endpoints') else {}
        apply_bridge_policy(name, policy.get('vlan', 0), policy, bound, jumps)


def clear_nft_legacy():
    """Remove the previous nft implementation (bridge-scope was not usable)."""
    global _NFT_CLEARED
    if _NFT_CLEARED:
        return
    try:
        host('/usr/sbin/nft', 'delete', 'table', 'bridge', 'agentone_netd')
    except subprocess.CalledProcessError:
        pass
    _NFT_CLEARED = True


def reconcile(item, policies=None, bindings=None):
    identifier, vlan = validate(item)
    bridge, tagged = f'br-vpc-{vlan}', f'bond_virt.{vlan}'
    owner = 'agentone:vpc:' + identifier
    current = links()
    if item['state'] == 'RELEASING':
        for name in (bridge, tagged):
            if name in current:
                owned(current[name], owner)
        if bridge in current:
            ports = [x['ifname'] for x in current.values() if x.get('master') == bridge]
            if any(x != tagged for x in ports):
                raise RuntimeError('bridge still has workload endpoints')
        clear_policy(bridge)
        if tagged in current:
            host('/usr/sbin/ip', 'link', 'delete', tagged)
        if bridge in current:
            host('/usr/sbin/ip', 'link', 'delete', bridge)
        fresh = links()
        if bridge in fresh or tagged in fresh:
            raise RuntimeError('interface deletion not observed')
        return 'ABSENT'
    if 'bond_virt' not in current:
        raise RuntimeError('business uplink missing')
    if bridge not in current:
        # Keep it down until ownership and default-deny are installed.
        host('/usr/sbin/ip', 'link', 'add', bridge, 'type', 'bridge')
        host('/usr/sbin/ip', 'link', 'set', bridge, 'alias', owner)
    else:
        owned(current[bridge], owner)
        if current[bridge].get('linkinfo', {}).get('info_kind') != 'bridge':
            raise RuntimeError('expected bridge')
    if tagged not in current:
        host('/usr/sbin/ip', 'link', 'add', 'link', 'bond_virt', 'name', tagged,
             'type', 'vlan', 'id', str(vlan))
        host('/usr/sbin/ip', 'link', 'set', tagged, 'alias', owner)
    else:
        owned(current[tagged], owner)
        data = current[tagged].get('linkinfo', {})
        if data.get('info_kind') != 'vlan' or data.get('info_data', {}).get('id') != vlan:
            raise RuntimeError('VLAN device mismatch')
    host('/usr/sbin/ip', 'link', 'set', tagged, 'master', bridge)
    # Install the deny/grant policy after the ports exist, before the bridge is up.
    fresh = links()
    managed = [name for name, link in fresh.items()
               if name.startswith('br-vpc-')
               and link.get('ifalias', '').startswith('agentone:vpc:')]
    if bindings is None:
        bindings = {name: fdb_bindings(name) if (policies or {}).get(name, {}).get('endpoints') else {}
                    for name in managed}
    deny_bridges(managed, fresh, policies or {}, bindings)
    host('/usr/sbin/ip', 'link', 'set', tagged, 'up')
    host('/usr/sbin/ip', 'link', 'set', bridge, 'up')
    return 'READY'


EXT_VLAN = 199
EXT_BRIDGE = 'br-ext-%d' % EXT_VLAN
EXT_TAGGED = 'bond_virt.%d' % EXT_VLAN


def ensure_external():
    """Static external-network link for the unified egress proxy.

    VLAN 199 is the operator's external network (192.168.3.0/24, gateway
    192.168.3.254).  Only platform pods attach here; no workload VPC uses it.
    """
    current = links()
    if 'bond_virt' not in current:
        return 'NO_UPLINK'
    owner = 'agentone:external:%d' % EXT_VLAN
    if EXT_BRIDGE not in current:
        host('/usr/sbin/ip', 'link', 'add', EXT_BRIDGE, 'type', 'bridge')
        host('/usr/sbin/ip', 'link', 'set', EXT_BRIDGE, 'alias', owner)
    else:
        owned(current[EXT_BRIDGE], owner)
    if EXT_TAGGED not in current:
        host('/usr/sbin/ip', 'link', 'add', 'link', 'bond_virt',
             'name', EXT_TAGGED, 'type', 'vlan', 'id', str(EXT_VLAN))
        host('/usr/sbin/ip', 'link', 'set', EXT_TAGGED, 'alias', owner)
    else:
        owned(current[EXT_TAGGED], owner)
    host('/usr/sbin/ip', 'link', 'set', EXT_TAGGED, 'master', EXT_BRIDGE)
    host('/usr/sbin/ip', 'link', 'set', EXT_TAGGED, 'up')
    host('/usr/sbin/ip', 'link', 'set', EXT_BRIDGE, 'up')
    return 'READY'


def main():
    from kubernetes import client, config
    config.load_incluster_config()
    api = client.CoreV1Api()
    node = os.environ['NODE_NAME']
    if node not in ('ebn0001', 'ebn0002', 'ebn0003', 'hci0001'):
        raise RuntimeError('unregistered node')
    while True:
        try:
            desired = api.read_namespaced_config_map('agentone-network-desired', NAMESPACE)
            items = json.loads((desired.data or {}).get('vpcs', '[]'))
            policies = {'br-vpc-%d' % item['vlan']: {
                'vlan': item['vlan'],
                'endpoints': item.get('endpoints') or [],
                'grants': item.get('grants') or [],
            } for item in items}
            try:
                ensure_external()
            except Exception as exc:
                print('NETD_EXTERNAL_ERROR', type(exc).__name__, str(exc)[:500],
                      flush=True)
            bindings = {}
            for item in items:
                name = 'br-vpc-%d' % item['vlan']
                policy = policies[name]
                bindings[name] = (fdb_bindings(name)
                                  if policy.get('endpoints') and
                                  item['state'] == 'ACTIVE' else {})
            results = []
            for item in items:
                validate(item)
                name = 'br-vpc-%d' % item['vlan']
                policy = policies[name]
                digest = hash(json.dumps([item['state'], item['generation'],
                                          policy['endpoints'], policy['grants'],
                                          sorted(bindings[name].items())],
                                         sort_keys=True))
                cached = _APPLIED.get(item['id'])
                if cached and cached[0] == digest and cached[1] in ('READY', 'ABSENT'):
                    results.append({'id': item['id'],
                                    'generation': item['generation'],
                                    'phase': cached[1], 'error': None})
                    continue
                try:
                    phase, error = reconcile(item, policies, bindings), None
                except Exception as exc:
                    phase, error = 'ERROR', str(exc)[:500]
                if phase in ('READY', 'ABSENT'):
                    _APPLIED[item['id']] = (digest, phase)
                results.append({'id': item['id'], 'generation': item['generation'],
                                'phase': phase, 'error': error})
            api.patch_namespaced_config_map('agentone-network-' + node, NAMESPACE,
                {'data': {'status': json.dumps({'node': node, 'observed_at': time.time(),
                                              'vpcs': results})}})
            # Only after every bridge has its ebtables gate installed.
            clear_nft_legacy()
        except Exception as exc:
            # Losing desired-state access never authorizes cleanup.
            print('NETD_ERROR', type(exc).__name__, str(exc)[:500], flush=True)
        time.sleep(2)


if __name__ == '__main__':
    main()
