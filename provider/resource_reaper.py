"""Host-owned cleanup. A missing adapter retains capacity rather than guessing."""
import json

from .resource_ledger import ResourceLedger


class ResourceReaper:
    def __init__(self, store, adapters=None):
        self.store = store
        self.adapters = adapters or {}
        self.ledger = ResourceLedger(store)

    def release(self, resource):
        row = self.ledger.begin_release(resource['id'])
        failure = None
        if row['state'] != 'RELEASED':
            adapter = self.adapters.get((row['runtime_kind'], row['purpose']))
            try:
                if adapter is None:
                    failure = 'ADAPTER_UNAVAILABLE'
                else:
                    result = adapter.reconcile_and_destroy(row)
                    if type(result) is not dict or set(result) != {'absent', 'creation_settled'} or any(type(v) is not bool for v in result.values()):
                        failure = 'INVALID_CLEANUP_RECEIPT'
                    elif not all(result.values()):
                        failure = 'RESOURCE_NOT_CONFIRMED_ABSENT'
                if failure is None:
                    row = self.ledger.observe(row['id'], 'absent', creation_settled=True)
            except Exception:
                # Adapter exceptions can contain credentials, URLs or user content.
                failure = 'ADAPTER_CLEANUP_FAILED'
            if failure:
                row = self.ledger.observe(row['id'], 'unknown')
        if row['state'] != resource['state']:
            with self.store.tx() as con:
                self.store.event(con, row['execution_id'], 'CAPABILITY_RESOURCE_' + row['state'],
                                 json.dumps({'resource_id': row['id'], 'reason': failure or 'CLEANUP_CONFIRMED'}))
        return row['state'] == 'RELEASED'

    def release_execution(self, execution_id):
        results = [self.release(row) for row in self.ledger.pending(execution_id)]
        return all(results)
