"""Optimistic lifecycle control and sticky admission gates for local backends."""
import json
import re
import time

from .agent_domain import packed
from .db import Conflict
from .infra_configuration import LocalProbe, catalog, configuration_hash, match_provider, match_template
from .infra_registry import InfraRegistry, PERMISSION
from .products import require

SCHEMA = '''
CREATE TABLE IF NOT EXISTS infra_registry_control(
 resource_id TEXT PRIMARY KEY,revision INTEGER NOT NULL,checked_at REAL,
 config_sha256 TEXT,report_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS infra_backend_bindings(
 runtime_kind TEXT PRIMARY KEY,provider_id TEXT NOT NULL REFERENCES infra_providers(id),
 template_id TEXT NOT NULL REFERENCES infra_template_versions(id));
'''
FRESH_SECONDS = 300


def control(con, ref):
    row = con.execute('SELECT * FROM infra_registry_control WHERE resource_id=?', (ref,)).fetchone()
    return dict(row) if row else {'revision': 0, 'checked_at': None, 'config_sha256': None, 'report_json': '{}'}


def revision(con, ref, expected):
    if type(expected) is not int or expected < 0:
        raise ValueError('Invalid expected revision')
    value = control(con, ref)
    if value['revision'] != expected:
        raise Conflict('Registry revision changed')
    return value


def bump(con, ref, *, checked_at=None, report=None):
    old = control(con, ref)
    con.execute('INSERT INTO infra_registry_control VALUES(?,?,?,?,?) ON CONFLICT(resource_id) DO UPDATE SET revision=excluded.revision,checked_at=excluded.checked_at,config_sha256=excluded.config_sha256,report_json=excluded.report_json',
                (ref, old['revision'] + 1, checked_at if report is not None else old['checked_at'],
                 configuration_hash() if report is not None else old['config_sha256'], packed(report) if report is not None else old['report_json']))


def fresh(con, provider):
    value = control(con, provider['id'])
    age = time.time() - (value['checked_at'] or 0)
    if provider['health'] != 'HEALTHY' or not 0 <= age <= FRESH_SECONDS or value['config_sha256'] != configuration_hash():
        raise Conflict('Provider verification is missing, stale or failed')


class InfraControl(InfraRegistry):
    def __init__(self, store, probe=None):
        super().__init__(store)
        self.probe = probe or LocalProbe(store.root)

    def configuration(self, actor):
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            return catalog()

    def provider_action(self, actor, ref, payload, key):
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
            raise ValueError('Invalid idempotency key')
        if type(payload) is not dict or set(payload) != {'action', 'expected_revision'} or payload['action'] not in ('verify', 'enable', 'drain', 'disable'):
            raise ValueError('Invalid Provider action')
        action = payload['action']
        operation = 'provider-' + action + ':' + ref
        # Avoid blocking all admission on network I/O. Replayed reads don't probe.
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            row = con.execute('SELECT 1 FROM infra_registry_receipts WHERE actor=? AND operation=? AND idem_key=?', (actor, operation, key)).fetchone()
            if not row:
                provider = self.provider(con, ref)
                revision(con, ref, payload['expected_revision'])
                previous_sample = control(con, ref)['checked_at']
        if row:
            return self.mutation_in_replay(actor, operation, key, payload)
        report = None
        if action in ('verify', 'disable'):
            try:
                match_provider(provider)
                report = self.probe(provider['runtime_kinds'])
            except Exception:
                report = {kind: {'ok': False, 'error': 'CONFIGURATION_OR_PROBE_FAILED'} for kind in provider['runtime_kinds']}

        def perform(con):
            current = self.provider(con, ref)
            revision(con, ref, payload['expected_revision'])
            if report is not None and control(con, ref)['checked_at'] != previous_sample:
                raise Conflict('Provider verification sample changed')
            if action == 'verify':
                valid = set(report) == set(current['runtime_kinds']) and all(x.get('ok') is True for x in report.values())
                con.execute('UPDATE infra_providers SET health=? WHERE id=?', ('HEALTHY' if valid else 'UNHEALTHY', ref))
                bump(con, ref, checked_at=time.time(), report=report)
            elif action == 'enable':
                match_provider(current)
                fresh(con, current)
                selected = []
                for kind in current['runtime_kinds']:
                    rows = con.execute("SELECT * FROM infra_template_versions WHERE provider_id=? AND runtime_kind=? AND purpose='agent' AND state='READY' ORDER BY created_at,id", (ref, kind)).fetchall()
                    if not rows:
                        raise Conflict('A verified Agent template is required for every runtime')
                    template = dict(rows[-1])
                    match_template(template)
                    binding = con.execute('SELECT * FROM infra_backend_bindings WHERE runtime_kind=?', (kind,)).fetchone()
                    if binding and binding['provider_id'] != ref:
                        raise Conflict('Runtime is already managed by another Provider')
                    if self.unreleased(con, [kind]):
                        raise Conflict('Release existing leases before enabling or changing templates')
                    selected.append((kind, ref, template['id']))
                con.executemany('INSERT INTO infra_backend_bindings VALUES(?,?,?) ON CONFLICT(runtime_kind) DO UPDATE SET template_id=excluded.template_id', selected)
                con.execute("UPDATE infra_providers SET state='ACTIVE' WHERE id=?", (ref,))
                bump(con, ref)
            elif action == 'drain':
                if current['state'] != 'ACTIVE':
                    raise Conflict('Only an active Provider can drain')
                con.execute("UPDATE infra_providers SET state='DRAINING' WHERE id=?", (ref,))
                bump(con, ref)
            elif action == 'disable':
                if current['state'] not in ('REGISTERED', 'DRAINING', 'DISABLED'):
                    raise Conflict('Drain Provider before disabling')
                if self.unreleased(con, current['runtime_kinds']):
                    raise Conflict('Provider still has unreleased leases')
                if not report or set(report) != set(current['runtime_kinds']) or any(x.get('ok') is not True or x.get('managed_instances') != 0 for x in report.values()):
                    raise Conflict('Provider resources cannot be confirmed empty')
                con.execute("UPDATE infra_providers SET state='DISABLED' WHERE id=?", (ref,))
                bump(con, ref, checked_at=time.time(), report=report)
            return self.provider(con, ref)
        return self.mutation(actor, operation, key, payload, perform)

    def mutation_in_replay(self, actor, operation, key, payload):
        # Called after the completed preflight transaction, never within its lock.
        import hashlib
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            row = con.execute('SELECT * FROM infra_registry_receipts WHERE actor=? AND operation=? AND idem_key=?', (actor, operation, key)).fetchone()
            if row['request_hash'] != hashlib.sha256(packed(payload, 4096).encode()).hexdigest():
                raise Conflict('Idempotency key reused with different content')
            return json.loads(row['response_json'])

    @staticmethod
    def unreleased(con, kinds):
        placeholders = ','.join('?' for _ in kinds)
        main = con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED' AND provider IN (" + placeholders + ')', tuple(kinds)).fetchone()[0]
        children = con.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED' AND runtime_kind IN (" + placeholders + ')', tuple(kinds)).fetchone()[0]
        return main + children

    def template_action(self, actor, ref, payload, key):
        if type(payload) is not dict or set(payload) != {'action', 'expected_revision'} or payload['action'] not in ('verify', 'retire'):
            raise ValueError('Invalid template action')
        def perform(con):
            template = self.template(con, ref)
            revision(con, ref, payload['expected_revision'])
            if payload['action'] == 'verify':
                if template['state'] == 'RETIRED':
                    raise Conflict('Retired templates cannot be reactivated')
                provider = self.provider(con, template['provider_id'])
                match_provider(provider)
                fresh(con, provider)
                match_template(template)
                con.execute("UPDATE infra_template_versions SET state='READY' WHERE id=?", (ref,))
            else:
                con.execute("UPDATE infra_template_versions SET state='RETIRED' WHERE id=?", (ref,))
            bump(con, ref)
            return self.template(con, ref)
        return self.mutation(actor, 'template-' + payload['action'] + ':' + ref, key, payload, perform)


def bind_plan(con, plan):
    """Called under the execution submit/admission transaction, including legacy."""
    binding = con.execute('SELECT * FROM infra_backend_bindings WHERE runtime_kind=?', (plan['runtime_kind'],)).fetchone()
    if not binding:
        if plan.get('registry_provider_id'):
            raise Conflict('Pinned Provider binding is missing')
        return plan
    if plan.get('registry_provider_id') and (plan['registry_provider_id'] != binding['provider_id'] or plan.get('registry_template_id') != binding['template_id']):
        raise Conflict('Pinned infrastructure binding changed')
    provider = InfraRegistry.provider(con, binding['provider_id'])
    template = InfraRegistry.template(con, binding['template_id'])
    if provider['state'] != 'ACTIVE' or template['state'] != 'READY':
        raise Conflict('Provider or template does not accept new allocations')
    match_provider(provider)
    match_template(template)
    fresh(con, provider)
    if plan['cpu'] != template['cpu'] or plan['memory_mb'] != template['memory_mb'] or not plan['image'].endswith(template['image_digest']):
        raise Conflict('Pinned runtime plan differs from verified template')
    return plan | {'registry_provider_id': provider['id'], 'registry_template_id': template['id']}
