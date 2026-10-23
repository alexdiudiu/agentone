"""Owner-scoped persistent execution association; state remains explicit Memory/Workspace."""
import json,time,uuid
from .agent_domain import AgentDomain
from .db import Conflict
SCHEMA='''CREATE TABLE IF NOT EXISTS agent_sessions(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,workspace_id TEXT NOT NULL REFERENCES agent_workspaces(id),state TEXT NOT NULL,created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS executions_session ON infra_executions(json_extract(request_json,'$._agent.session_id'));'''

class Sessions:
    def __init__(self,store):self.store=store
    def create(self,owner,name,workspace):
        with self.store.tx() as con:
            AgentDomain.owned(con,'agent_workspaces',workspace,owner,live=True)
            AgentDomain.quota(con,'agent_sessions',owner,8,active=True)
            ref='session-'+uuid.uuid4().hex
            con.execute("INSERT INTO agent_sessions VALUES(?,?,?,?,'ACTIVE',?)",(ref,owner,name,workspace,time.time()))
            return AgentDomain.owned(con,'agent_sessions',ref,owner)
    def get(self,owner,ref):
        with self.store.tx() as con:
            value=AgentDomain.owned(con,'agent_sessions',ref,owner)
            value['executions']=[dict(x) for x in con.execute("SELECT id,state,created_at FROM infra_executions WHERE user_id=? AND json_extract(request_json,'$._agent.session_id')=? ORDER BY created_at LIMIT 100",(owner,ref))]
            return value
    def close(self,owner,ref):
        with self.store.tx() as con:
            AgentDomain.owned(con,'agent_sessions',ref,owner,live=True)
            if con.execute("SELECT 1 FROM infra_executions WHERE json_extract(request_json,'$._agent.session_id')=? AND state NOT IN ('SUCCEEDED','FAILED','CANCELED')",(ref,)).fetchone():raise Conflict('Session busy')
            con.execute("UPDATE agent_sessions SET state='CLOSED' WHERE id=?",(ref,))
            return {'closed':True}
