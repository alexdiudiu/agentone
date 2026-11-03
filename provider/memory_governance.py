"""Read-only current provenance and scoped deletion impact; never global erasure."""
from .long_memory import LongMemory, valid_key

FIELDS='key,revision,state,writer_kind,writer_id,source_conversation_id,source_execution_id,created_at,updated_at'


class MemoryGovernance:
    def __init__(self,store):self.store=store

    @staticmethod
    def current(con,namespace,key):
        return con.execute('SELECT '+FIELDS+' FROM long_memory_records WHERE namespace_id=? AND key=?',(namespace,key)).fetchone()

    @staticmethod
    def metadata(row,key):
        return {'key':key,'revision':row['revision'] if row else 0,'state':row['state'] if row else 'MISSING',
                'updated_at':row['updated_at'] if row else None}

    @staticmethod
    def origin(con,owner,agent_id,row):
        if row is None:return {'kind':'none','verified':True}
        if row['writer_kind']=='owner' and row['writer_id']==owner and row['source_execution_id'] is None and row['source_conversation_id'] is None:
            return {'kind':'owner','verified':True,'actor_id':owner}
        if row['writer_kind']=='restore' and row['state']=='DELETED' and row['writer_id']==owner and row['source_execution_id'] is None and row['source_conversation_id'] is None:
            return {'kind':'restored_deletion','verified':True,'actor_id':owner}
        if row['writer_kind']=='execution' and row['writer_id']==row['source_execution_id']:
            source=con.execute('''SELECT e.id AS execution_id,e.state AS execution_state,
                c.id AS conversation_id,c.state AS conversation_state,
                EXISTS(SELECT 1 FROM conversation_results r WHERE r.execution_id=e.id) AS success_receipt
                FROM infra_executions e JOIN conversation_turns t ON t.execution_id=e.id
                JOIN conversations c ON c.id=t.conversation_id
                JOIN conversation_publications p ON p.id=c.publication_id
                WHERE e.id=? AND e.user_id=? AND t.owner=? AND c.owner=? AND p.owner=? AND p.product_id=? AND c.id=?''',
                (row['source_execution_id'],owner,owner,owner,owner,agent_id,row['source_conversation_id'])).fetchone()
            if source:
                return {'kind':'execution','verified':True,'execution_id':source['execution_id'],'execution_state':source['execution_state'],
                        'conversation_id':source['conversation_id'],'conversation_state':source['conversation_state'],
                        'success_result_committed':bool(source['success_receipt']),
                        'written_by_failed_or_canceled_execution':source['execution_state'] in ('FAILED','CANCELED')}
        # No foreign identifiers or application bodies leave an unverified relationship.
        return {'kind':'unverified','verified':False}

    def provenance(self,owner,agent_id,key):
        valid_key(key)
        with self.store.tx() as con:
            ns=LongMemory.namespace(con,owner,agent_id,'memory:read');row=self.current(con,ns['id'],key)
            return {'record':self.metadata(row,key),'origin':self.origin(con,owner,agent_id,row),'coverage':'current_revision_only'}

    def forget_preview(self,owner,agent_id,key):
        valid_key(key)
        with self.store.tx() as con:
            ns=LongMemory.namespace(con,owner,agent_id,'memory:read');row=self.current(con,ns['id'],key)
            active=con.execute('''SELECT count(DISTINCT e.id) FROM infra_executions e
                JOIN conversation_turns t ON t.execution_id=e.id JOIN conversations c ON c.id=t.conversation_id
                JOIN conversation_publications p ON p.id=c.publication_id
                JOIN external_bindings b ON b.revision_id=c.revision_id AND b.kind='memory_longterm'
                WHERE e.user_id=? AND t.owner=? AND c.owner=? AND p.owner=? AND p.product_id=?
                AND json_extract(b.policy_json,'$.namespace_id')=?
                AND (e.state NOT IN ('SUCCEEDED','FAILED','CANCELED') OR EXISTS(
                    SELECT 1 FROM runtime_leases l WHERE l.execution_id=e.id AND l.state!='RELEASED'))''',
                (owner,owner,owner,owner,agent_id,ns['id'])).fetchone()[0]
            from .memory_forget import ForgetLedger
            protected=ForgetLedger.configured() is not None
            return {'record':self.metadata(row,key),'origin':self.origin(con,owner,agent_id,row),
                    'delete_effect':'clear_current_value_and_increment_tombstone' if row and row['state']=='ACTIVE' else 'write_or_advance_tombstone_only',
                    'required_expected_revision':row['revision'] if row else 0,
                    'active_bound_executions':active,'active_execution_coverage':'current_owner_agent_namespace_bindings_only',
                    'stops_active_executions':False,'global_erasure_supported':False,
                    'retained_metadata':['key','revision','tombstone','operation_receipts','audit','provenance_identifiers'],
                    'copy_categories':[
                        {'kind':'host_long_memory_receipts_and_audit','status':'metadata_only_by_contract','per_key_content_scan':False},
                        {'kind':'guest_runtime','status':'may_hold_previously_delivered_values','automatically_deleted_by_key_delete':False},
                        {'kind':'messages_workspace_artifacts_exports_model_context','status':'not_scanned_may_contain_copies','automatically_deleted_by_key_delete':False},
                        {'kind':'sqlite_pages_wal_backups','status':'not_enumerated_or_physically_erased','automatically_deleted_by_key_delete':False}],
                    'restore_reconciliation_required':True,'restore_reconciliation_implemented':protected,
                    'restore_reconciliation_scope':'latest_independent_deletion_ledger' if protected else 'unconfigured'}
