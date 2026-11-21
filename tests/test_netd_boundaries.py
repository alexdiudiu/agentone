import unittest
import uuid

from agentone import netd


class NetworkInputTests(unittest.TestCase):
    def item(self, **extra):
        return {'id': str(uuid.uuid4()), 'vlan': 200, 'cidr': '10.64.0.0/24',
                'state': 'ACTIVE', 'generation': 1, **extra}

    def test_reserved_external_vlan_rejected(self):
        with self.assertRaises(ValueError):
            netd.validate(self.item(vlan=199))

    def test_outside_trunk_rejected(self):
        with self.assertRaises(ValueError):
            netd.validate(self.item(vlan=1001))

    def test_management_and_storage_ranges_rejected(self):
        for cidr in ('172.16.3.0/24', '10.34.3.0/24', '10.64.0.0/16'):
            with self.subTest(cidr=cidr), self.assertRaises(ValueError):
                netd.validate(self.item(cidr=cidr))

    def test_argument_injection_rejected(self):
        with self.assertRaises(ValueError):
            netd.validate(self.item(vlan='200; ip link delete bond_mgmt'))

    def test_unknown_or_stale_state_rejected(self):
        for change in ({'state': 'DELETED'}, {'generation': 0}):
            with self.assertRaises(ValueError):
                netd.validate(self.item(**change))

    def test_existing_interface_must_match_exact_vpc_owner(self):
        owner = 'agentone:vpc:' + str(uuid.uuid4())
        for alias in ('', 'some-other-service', 'agentone:vpc:' + str(uuid.uuid4())):
            with self.assertRaises(RuntimeError):
                netd.owned({'ifname': 'br-vpc-200', 'ifalias': alias}, owner)

    def test_valid_pool_edges(self):
        for vlan in (200, 1000):
            netd.validate(self.item(vlan=vlan))


class EbtablesPolicyTests(unittest.TestCase):
    def policy(self):
        return {
            'vlan': 200,
            'endpoints': [
                {'mac': '52:54:00:00:00:01', 'ip': '10.64.8.128'},
                {'mac': '52:54:00:00:00:02', 'ip': '10.64.8.10'},
            ],
            'grants': [{'src': '52:54:00:00:00:01',
                        'dst': '52:54:00:00:00:02'}],
        }

    def test_unbound_identities_are_fail_closed(self):
        rules = netd.ebtables_rules(self.policy(), {})
        self.assertEqual(rules, [['-j', 'DROP']])

    def test_accepts_bind_ingress_mac_and_ip(self):
        bindings = {'52:54:00:00:00:01': 'veth-a',
                    '52:54:00:00:00:02': 'veth-b'}
        rules = netd.ebtables_rules(self.policy(), bindings)
        arp = [r for r in rules if 'ARP' in r]
        ip = [r for r in rules if 'IPv4' in r]
        self.assertEqual(len(arp), 2)
        self.assertTrue(all('-i' in r for r in arp))
        self.assertTrue(all('--arp-mac-src' in r and '--arp-ip-src' in r
                            for r in arp))
        # both directions, each bound to the sender's ingress
        self.assertEqual(len(ip), 2)
        a_to_b = [r for r in ip if r[r.index('-i') + 1] == 'veth-a'][0]
        self.assertIn('--ip-src', a_to_b)
        self.assertEqual(a_to_b[a_to_b.index('--ip-src') + 1], '10.64.8.128')
        self.assertEqual(a_to_b[a_to_b.index('-d') + 1], '52:54:00:00:00:02')
        self.assertEqual(a_to_b[a_to_b.index('--ip-dst') + 1], '10.64.8.10')
        self.assertEqual(rules[-1], ['-j', 'DROP'])

    def test_unlearned_identity_cannot_be_used_as_sender(self):
        bindings = {'52:54:00:00:00:01': 'veth-a'}  # peer not learned yet
        rules = netd.ebtables_rules(self.policy(), bindings)
        b = '52:54:00:00:00:02'
        self.assertFalse([r for r in rules if '-s' in r and r[r.index('-s') + 1] == b])
        self.assertEqual(rules[-1], ['-j', 'DROP'])

    def test_no_ipv6_accept(self):
        bindings = {'52:54:00:00:00:01': 'veth-a',
                    '52:54:00:00:00:02': 'veth-b'}
        text = ' '.join(' '.join(r) for r in
                        netd.ebtables_rules(self.policy(), bindings))
        self.assertNotIn('IPv6', text)
        self.assertNotIn('ip6', text)

    def test_chain_is_bridge_scoped_and_swapped_without_gap(self):
        calls = []
        orig_host, orig_jumps = netd.host, netd.forward_jumps
        netd.host = lambda *a, **k: calls.append(list(a)) or ''
        netd.forward_jumps = lambda: {'br-vpc-199': 'AONE199g1'}
        netd._CHAINS.clear()
        try:
            bindings = {'52:54:00:00:00:01': 'veth-a',
                        '52:54:00:00:00:02': 'veth-b'}
            netd.apply_bridge_policy('br-vpc-199', 199, self.policy(), bindings)
        finally:
            netd.host, netd.forward_jumps = orig_host, orig_jumps
            netd._CHAINS.clear()
        joined = [' '.join(c) for c in calls]
        # new chain fully populated before it is referenced
        insert = next(i for i, c in enumerate(joined)
                      if ' -I FORWARD 1 --logical-in br-vpc-199' in c)
        self.assertTrue(insert > 0)
        self.assertTrue(any('DROP' in c for c in joined[:insert]))
        self.assertTrue(any('--logical-in br-vpc-199' in c for c in joined))
        self.assertTrue(any(' -j DROP' in c for c in joined[:insert]))
        old_delete = [i for i, c in enumerate(joined)
                      if ' -D FORWARD' in c and 'AONE199g1' in c]
        self.assertTrue(old_delete and old_delete[0] > insert)
