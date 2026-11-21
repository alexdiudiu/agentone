"""Run as root under `unshare -n`; never run in the host network namespace."""
import os
import subprocess
import sys
import uuid

from agentone import netd

if os.readlink('/proc/self/ns/net') == os.readlink('/proc/1/ns/net'):
    raise RuntimeError('refusing to test in host network namespace')


def run(*args, input=None):
    return subprocess.run(list(args), input=input, capture_output=True,
                          text=True, check=True).stdout


netd.host = run
run('/usr/sbin/ip', 'link', 'add', 'bond_virt', 'type', 'dummy')
run('/usr/sbin/ip', 'link', 'set', 'bond_virt', 'up')
item = {'id': str(uuid.uuid4()), 'vlan': 987, 'cidr': '10.67.19.0/24',
        'generation': 1, 'state': 'ACTIVE'}
assert netd.reconcile(item) == 'READY'
assert netd.reconcile(item) == 'READY'
rules = run('/usr/sbin/nft', 'list', 'table', 'bridge', 'agentone_netd')
assert 'br-vpc-987' in rules and 'drop' in rules
mac1, mac2 = '02:00:00:00:00:01', '02:00:00:00:00:02'
assert netd.reconcile(item, {'br-vpc-987': {
    'endpoints': [mac1, mac2],
    'grants': [{'src': mac1, 'dst': mac2}]}}) == 'READY'
rules = run('/usr/sbin/nft', 'list', 'table', 'bridge', 'agentone_netd')
assert 'grant' in rules and 'spoof' in rules and 'arp' in rules and mac1 in rules
run('/usr/sbin/ip', 'link', 'add', 'test-endpoint', 'type', 'dummy')
run('/usr/sbin/ip', 'link', 'set', 'test-endpoint', 'master', 'br-vpc-987')
item['state'] = 'RELEASING'
try:
    netd.reconcile(item)
except RuntimeError as error:
    assert 'endpoints' in str(error)
else:
    raise AssertionError('deleted a bridge with workload endpoints')
run('/usr/sbin/ip', 'link', 'delete', 'test-endpoint')
assert netd.reconcile(item) == 'ABSENT'
assert netd.reconcile(item) == 'ABSENT'
run('/usr/sbin/ip', 'link', 'add', 'br-vpc-987', 'type', 'bridge')
item['state'] = 'ACTIVE'
try:
    netd.reconcile(item)
except RuntimeError as error:
    assert 'ownership' in str(error)
else:
    raise AssertionError('adopted an unowned host bridge')
print('NETD_LINUX_ACCEPTANCE_PASSED: idempotency, deny rules, endpoint guard, cleanup, ownership')
