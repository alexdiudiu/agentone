"""Platform metadata controls; disabling execution never disables resource reclamation."""
import json
import time
from .db import Conflict
from .agent_domain import Missing
from .infra_control import control,bump,revision
from .infra_registry import InfraRegistry,PERMISSION
from .products import require

KINDS=('browser','code_execution','mcp_remote','memory_longterm','knowledge','mcp_business')


def require_enabled(con,kind):
    report=json.loads(control(con,'capability-service:'+kind)['report_json'])
    if report.get('state')=='DISABLED' or report.get('health')=='UNHEALTHY':raise Conflict('Capability service disabled or verification failed')


class CapabilityServices(InfraRegistry):
    @staticmethod
    def view(con,kind):
        if kind not in KINDS:raise Missing('Capability service not found')
        from .harness_contract import CAPABILITIES
        cap=CAPABILITIES[kind];row=control(con,'capability-service:'+kind);report=json.loads(row['report_json'])
        return {'id':kind,'implementation_id':cap['implementation_id'],'configured':cap['state']=='implemented',
                'state':report.get('state','ENABLED') if cap['state']=='implemented' else 'UNAVAILABLE',
                'health':report.get('health','UNVERIFIED'),'revision':row['revision'],'checked_at':row['checked_at'],
                'scope':cap.get('scope','execution'),'changes_user_grants':False}
    def listing(self,owner):
        with self.store.tx() as con:
            require(con,owner,PERMISSION);return [self.view(con,k) for k in KINDS]
    def verify(self,kind):
        if kind=='browser':
            from .browser_adapter import BrowserAdapter,IMAGE,security_options
            adapter=BrowserAdapter(self.store.root)
            try:adapter.client.images.get(IMAGE);security_options()
            finally:adapter.client.close()
        elif kind=='code_execution':
            from .code_adapter import CodeAdapter
            from .adapter import IMAGE
            adapter=CodeAdapter(self.store.root)
            try:adapter.client.images.get(IMAGE)
            finally:adapter.client.close()
        elif kind=='mcp_business':
            from .business_backend import BACKEND
            if BACKEND is None or BACKEND({'seq':1,'op':'mcp.list'}).get('sdk_version')!='2.3.0':raise ValueError('Business MCP unavailable')
        elif kind=='knowledge':
            from .knowledge import ledger
            ledger().read()
        elif kind=='memory_longterm':
            from .memory_forget import ForgetLedger
            ledger=ForgetLedger.configured()
            if ledger is None:raise Conflict('Deletion journal required')
            ledger.read()
        elif kind=='mcp_remote':
            from .mcp_remote_bindings import BACKENDS
            from .mcp_remote_contract import CONNECTION_ID
            if BACKENDS[CONNECTION_ID]({'seq':1,'op':'mcp.list'}).get('sdk_version')!='2.3.0':raise ValueError('SDK drift')
    def action(self,owner,kind,payload,key):
        if type(payload) is not dict or set(payload)!={'action','expected_revision'} or payload['action'] not in ('verify','enable','disable'):raise ValueError('Invalid service action')
        if kind not in KINDS:raise Missing('Capability service not found')
        with self.store.tx() as con:
            require(con,owner,PERMISSION);current=self.view(con,kind)
            if not current['configured']:raise Conflict('Capability service not configured by operator')
        health=None
        if payload['action']=='verify':
            try:self.verify(kind);health='HEALTHY'
            except Exception:health='UNHEALTHY'
        def perform(con):
            current=self.view(con,kind);revision(con,'capability-service:'+kind,payload['expected_revision'])
            if not current['configured']:raise Conflict('Capability service not configured by operator')
            report={'state':'DISABLED' if payload['action']=='disable' else 'ENABLED' if payload['action']=='enable' else current['state'],
                    'health':health or current['health']}
            if payload['action']=='enable' and current['health']!='HEALTHY':raise Conflict('Verify capability service before enabling')
            bump(con,'capability-service:'+kind,checked_at=time.time() if health else current['checked_at'],report=report)
            return self.view(con,kind)
        return self.mutation(owner,'capability-service-'+payload['action']+':'+kind,key,payload,perform)
