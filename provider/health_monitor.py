"""Worker-owned read-only probes; no implicit grants, activation or config adoption."""
import logging
import threading
import time

from .agent_domain import packed
from .infra_configuration import LocalProbe, configuration_hash, match_provider
from .infra_control import control
from .infra_registry import InfraRegistry

SCHEMA = '''
CREATE TABLE IF NOT EXISTS infra_health_events(
 seq INTEGER PRIMARY KEY,provider_id TEXT NOT NULL REFERENCES infra_providers(id),
 source TEXT NOT NULL CHECK(source='worker-controller'),old_health TEXT NOT NULL,
 new_health TEXT NOT NULL,observed_at REAL NOT NULL);
'''
REFRESH_SECONDS = 120
log = logging.getLogger(__name__)


class HealthMonitor:
    def __init__(self, store, probe=None):
        self.store = store
        self.probe = probe or LocalProbe(store.root)
        self.stopped = threading.Event()
        self.thread = None

    def refresh_due(self):
        with self.store.tx() as con:
            ids = [row[0] for row in con.execute("SELECT id FROM infra_providers WHERE state IN ('ACTIVE','DRAINING') ORDER BY id")]
        refreshed = 0
        for ref in ids:
            if self.stopped.is_set():
                break
            with self.store.tx() as con:
                provider = InfraRegistry.provider(con, ref)
                before = control(con, ref)
                if provider['state'] not in ('ACTIVE', 'DRAINING'):
                    continue
                age = time.time() - (before['checked_at'] or 0)
                if 0 <= age < REFRESH_SECONDS:
                    continue
            confirmed_hash = before['config_sha256']
            sampled_hash = configuration_hash()
            try:
                match_provider(provider)
                if confirmed_hash != sampled_hash:
                    raise ValueError('Configuration drift requires explicit verification')
                report = self.probe(provider['runtime_kinds'])
            except Exception:
                report = {kind: {'ok': False, 'error': 'CONFIGURATION_OR_PROBE_FAILED'} for kind in provider['runtime_kinds']}
            healthy = set(report) == set(provider['runtime_kinds']) and all(value.get('ok') is True for value in report.values())
            health = 'HEALTHY' if healthy else 'UNHEALTHY'
            with self.store.tx() as con:
                current = InfraRegistry.provider(con, ref)
                latest = control(con, ref)
                if (self.stopped.is_set() or current['state'] != provider['state'] or
                    latest['revision'] != before['revision'] or latest['checked_at'] != before['checked_at'] or
                    configuration_hash() != sampled_hash):
                    continue
                changed = current['health'] != health
                con.execute('UPDATE infra_providers SET health=? WHERE id=?', (health, ref))
                observed_at = time.time()
                con.execute('UPDATE infra_registry_control SET revision=?,checked_at=?,report_json=? WHERE resource_id=?',
                            (latest['revision'] + int(changed), observed_at, packed(report), ref))
                if changed:
                    con.execute("INSERT INTO infra_health_events(provider_id,source,old_health,new_health,observed_at) VALUES(?,'worker-controller',?,?,?)",
                                (ref, current['health'], health, observed_at))
                refreshed += 1
        return refreshed

    def run(self):
        while not self.stopped.is_set():
            try:
                self.refresh_due()
            except Exception as error:
                # A crashed probe never extends validity; admission expires closed.
                log.warning('Health controller sample failed: %s', type(error).__name__)
            self.stopped.wait(1)

    def start(self):
        if self.thread is not None:
            raise RuntimeError('Health monitor already started')
        self.thread = threading.Thread(target=self.run, name='infra-health', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(timeout=1)
