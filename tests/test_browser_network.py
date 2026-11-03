import copy
import unittest
from unittest.mock import Mock

import docker

from provider.browser_network import BrowserNetwork, OPTIONS, labels, network_name


class BrowserNetworkTests(unittest.TestCase):
    def setUp(self):
        self.row = {'id': 'lease-test', 'execution_id': 'execution-test'}
        self.client = Mock()
        self.current = None
        self.client.networks.get.side_effect = self.get
        self.client.networks.create.side_effect = self.create
        self.adapter = BrowserNetwork(self.client)

    def get(self, name):
        if self.current is None:
            raise docker.errors.NotFound('absent')
        return self.current

    def create(self, name, **kwargs):
        self.current = Mock(id='network-id', attrs={'Driver': kwargs['driver'],
            'Internal': kwargs['internal'], 'EnableIPv6': kwargs['enable_ipv6'],
            'Options': kwargs['options'], 'Labels': kwargs['labels'], 'Containers': {}})
        self.current.remove.side_effect = lambda: setattr(self, 'current', None)
        return self.current

    def test_gateway_mode_and_private_labels_are_enforced(self):
        self.adapter.create(self.row)
        kwargs = self.client.networks.create.call_args.kwargs
        self.assertTrue(kwargs['internal'])
        self.assertFalse(kwargs['enable_ipv6'])
        self.assertEqual(kwargs['options'], OPTIONS)
        self.assertEqual(kwargs['labels'], labels(self.row))

    def test_untrusted_id_cannot_inject_network_name(self):
        name = network_name(self.row | {'id': '../../foreign/name'})
        self.assertRegex(name, r'^aone-browser-net-[a-f0-9]{24}$')

    def test_duplicate_create_refused(self):
        self.adapter.create(self.row)
        with self.assertRaises(ValueError):
            self.adapter.create(self.row)
        self.assertEqual(self.client.networks.create.call_count, 1)

    def test_unsupported_or_drifted_isolation_fails_closed(self):
        item = self.adapter.create(self.row)
        original = copy.deepcopy(item.attrs)
        for key, value in [('Driver', 'host'), ('Internal', False), ('EnableIPv6', True), ('Options', {})]:
            item.attrs = original | {key: value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.adapter.verify(item)

    def test_foreign_label_or_id_cannot_delete_network(self):
        self.adapter.create(self.row)
        for row in [self.row | {'execution_id': 'foreign'}, self.row | {'network_id': 'foreign'}]:
            with self.assertRaises(ValueError):
                self.adapter.destroy(row)
        self.current.remove.assert_not_called()

    def test_network_with_endpoints_is_not_force_deleted(self):
        self.adapter.create(self.row)
        self.current.attrs['Containers'] = {'remaining': {}}
        with self.assertRaises(ValueError):
            self.adapter.destroy(self.row)
        self.current.remove.assert_not_called()

    def test_api_error_while_object_remains_preserves_failure(self):
        self.adapter.create(self.row)
        self.current.remove.side_effect = docker.errors.APIError('uncertain delete')
        with self.assertRaises(docker.errors.APIError):
            self.adapter.destroy(self.row)

    def test_delete_error_after_confirmed_absence_is_accepted(self):
        self.adapter.create(self.row)
        def remove():
            self.current = None
            raise docker.errors.APIError('late transport error')
        self.current.remove.side_effect = remove
        self.assertTrue(self.adapter.destroy(self.row)['absent'])

    def test_unknown_create_is_not_retried_and_can_be_reconciled(self):
        def uncertain(name, **kwargs):
            self.create(name, **kwargs)
            raise docker.errors.APIError('create response lost')
        self.client.networks.create.side_effect = uncertain
        with self.assertRaises(docker.errors.APIError):
            self.adapter.create(self.row)
        with self.assertRaises(ValueError):
            self.adapter.create(self.row)
        self.assertEqual(self.client.networks.create.call_count, 1)
        self.assertTrue(self.adapter.destroy(self.row)['absent'])
