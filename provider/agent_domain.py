"""Owner-scoped Agent One prototype objects; no host execution of uploaded code."""
import base64
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from .db import Conflict

PROTOCOL = 'agentone-python-v1'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS agent_assets(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_versions(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),asset_id TEXT NOT NULL REFERENCES agent_assets(id),source_b64 TEXT NOT NULL,sha256 TEXT NOT NULL,protocol TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_service_revisions(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),version_id TEXT NOT NULL REFERENCES agent_versions(id),workspace_id TEXT NOT NULL REFERENCES agent_workspaces(id),config_json TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_workspaces(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS workspace_snapshots(workspace_id TEXT NOT NULL REFERENCES agent_workspaces(id),revision INTEGER NOT NULL,files_json TEXT NOT NULL,size INTEGER NOT NULL,execution_id TEXT,created_at REAL NOT NULL,PRIMARY KEY(workspace_id,revision));
CREATE TABLE IF NOT EXISTS workspace_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id TEXT NOT NULL,owner TEXT NOT NULL,kind TEXT NOT NULL,detail TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_version_dependencies(version_id TEXT PRIMARY KEY REFERENCES agent_versions(id),profile_id TEXT NOT NULL,bundle_sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS agent_version_owner ON agent_versions(owner);
CREATE INDEX IF NOT EXISTS workspace_event_scope ON workspace_events(workspace_id,seq);
CREATE INDEX IF NOT EXISTS execution_workspace ON infra_executions(json_extract(request_json,'$._agent.workspace_id'));
'''


class Missing(ValueError):
    pass


class Quota(ValueError):
    pass


def packed(value, maximum=16000):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(text.encode()) > maximum:
        raise Quota('JSON exceeds contract size')
    return text


def filename(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name) or '..' in name:
        raise ValueError('Workspace filenames must be safe single-level names')
    return name


def files_checked(files):
    if not isinstance(files, dict) or len(files) > 8:
        raise Quota('Workspace supports at most 8 files')
    result, size = {}, 0
    for name, value in files.items():
        filename(name)
        if not isinstance(value, str) or len(value) > 43000:
            raise Quota('Workspace file exceeds input limit')
        data = base64.b64decode(value, validate=True)
        if len(data) > 32000:
            raise Quota('Workspace file exceeds 32000 bytes')
        size += len(data)
        result[name] = base64.b64encode(data).decode()
    if size > 128000:
        raise Quota('Workspace snapshot exceeds 128000 bytes')
    return result, size


class AgentDomain:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def owned(con, table, ref, owner, live=False):
        row = con.execute(f'SELECT * FROM {table} WHERE id=? AND owner=?', (ref, owner)).fetchone()
        if row is None or (live and row['state'] != 'ACTIVE'):
            raise Missing('Resource not found')
        return dict(row)

    @staticmethod
    def quota(con, table, owner, limit, active=False):
        query = f'SELECT count(*) FROM {table} WHERE owner=?' + (" AND state='ACTIVE'" if active else '')
        if con.execute(query, (owner,)).fetchone()[0] >= limit:
            raise Quota('Owner resource quota exceeded')

    @staticmethod
    def audit(con, workspace, kind, detail=''):
        con.execute('INSERT INTO workspace_events(workspace_id,owner,kind,detail,created_at) VALUES(?,?,?,?,?)',
                    (workspace['id'], workspace['owner'], kind, detail, time.time()))

    @staticmethod
    def busy(con, wid):
        return con.execute('''SELECT 1 FROM infra_executions e WHERE json_extract(e.request_json,'$._agent.workspace_id')=?
        AND (e.state NOT IN ('SUCCEEDED','FAILED','CANCELED') OR EXISTS(SELECT 1 FROM runtime_leases l WHERE l.execution_id=e.id AND l.state!='RELEASED')
        OR EXISTS(SELECT 1 FROM capability_resource_leases l WHERE l.execution_id=e.id AND l.state!='RELEASED')) LIMIT 1''', (wid,)).fetchone() is not None

    def asset(self, owner, name):
        with self.store.tx() as con:
            self.quota(con, 'agent_assets', owner, 8)
            ref = 'asset-' + uuid.uuid4().hex
            con.execute('INSERT INTO agent_assets VALUES(?,?,?,?)', (ref, owner, name, time.time()))
            return self.owned(con, 'agent_assets', ref, owner)

    def version(self, owner, asset, source_b64, sha256, protocol, dependency_profile="stdlib-v1"):
        from .dependencies import profile
        dependency = profile(dependency_profile)
        from .conversation_protocol import PROTOCOL as CONVERSATION_PROTOCOL
        if protocol not in (PROTOCOL, CONVERSATION_PROTOCOL):
            raise ValueError('Unsupported Agent protocol')
        if len(source_b64) > 40000:
            raise Quota('Agent source exceeds 30000 bytes')
        source = base64.b64decode(source_b64, validate=True)
        if not 0 < len(source) <= 30000 or b'\x00' in source:
            raise ValueError('Invalid Agent source')
        source.decode('utf-8')
        if hashlib.sha256(source).hexdigest() != sha256:
            raise ValueError('Agent source checksum mismatch')
        with self.store.tx() as con:
            self.owned(con, 'agent_assets', asset, owner)
            self.quota(con, 'agent_versions', owner, 32)
            ref = 'av-' + uuid.uuid4().hex
            con.execute('INSERT INTO agent_versions VALUES(?,?,?,?,?,?,?)',
                        (ref, owner, asset, base64.b64encode(source).decode(), sha256, protocol, time.time()))
            if dependency_profile != 'stdlib-v1':
                con.execute('INSERT INTO agent_version_dependencies VALUES(?,?,?)', (ref,dependency_profile,dependency['sha256']))
            value = self.owned(con, 'agent_versions', ref, owner)
            value.update(self.version_dependency(con,ref))
            value.pop('source_b64')
            return value

    @staticmethod
    def version_dependency(con, ref):
        from .dependencies import profile
        row=con.execute('SELECT profile_id,bundle_sha256 FROM agent_version_dependencies WHERE version_id=?',(ref,)).fetchone()
        if row is None:
            return {'dependency_profile':'stdlib-v1','dependency_sha256':None}
        current=profile(row['profile_id'])
        if current['sha256']!=row['bundle_sha256']:
            raise ValueError('Pinned dependency profile drift')
        return {'dependency_profile':row['profile_id'],'dependency_sha256':row['bundle_sha256'],'model_mode':current['model_mode']}

    def workspace(self, owner, name):
        with self.store.tx() as con:
            self.quota(con, 'agent_workspaces', owner, 8, active=True)
            ref = 'ws-' + uuid.uuid4().hex
            con.execute("INSERT INTO agent_workspaces VALUES(?,?,?,0,'ACTIVE',?)", (ref, owner, name, time.time()))
            con.execute('INSERT INTO workspace_snapshots VALUES(?,0,\'{}\',0,NULL,?)', (ref, time.time()))
            value = self.owned(con, 'agent_workspaces', ref, owner, live=True)
            self.audit(con, value, 'CREATED')
            return value

    def get_workspace(self, owner, ref):
        with self.store.tx() as con:
            value = self.owned(con, 'agent_workspaces', ref, owner, live=True)
            snapshot = con.execute('SELECT files_json,size FROM workspace_snapshots WHERE workspace_id=? AND revision=?', (ref, value['revision'])).fetchone()
            value.update(files=json.loads(snapshot['files_json']), size=snapshot['size'], busy=self.busy(con, ref))
            return value

    def snapshot(self, con, workspace, files, expected, execution=None):
        if workspace['revision'] != expected:
            raise Conflict('Workspace revision conflict')
        encoded, size = files_checked(files)
        history = con.execute('SELECT count(*) n,coalesce(sum(size),0) size FROM workspace_snapshots WHERE workspace_id=?', (workspace['id'],)).fetchone()
        if history['n'] >= 64:
            raise Quota('Workspace history revision quota exceeded')
        total = history['size']
        if total + size > 1048576:
            raise Quota('Workspace history quota exceeded')
        revision = expected + 1
        con.execute('INSERT INTO workspace_snapshots VALUES(?,?,?,?,?,?)',
                    (workspace['id'], revision, packed(encoded, 200000), size, execution, time.time()))
        con.execute('UPDATE agent_workspaces SET revision=? WHERE id=?', (revision, workspace['id']))
        self.audit(con, workspace, 'EXECUTION_COMMITTED' if execution else 'FILES_UPDATED', packed({'revision': revision, 'execution_id': execution}))
        return revision

    def update_workspace(self, owner, ref, expected, files):
        with self.store.tx() as con:
            value = self.owned(con, 'agent_workspaces', ref, owner, live=True)
            if self.busy(con, ref):
                raise Conflict('Workspace busy')
            self.snapshot(con, value, files, expected)
        return self.get_workspace(owner, ref)

    def delete_workspace(self, owner, ref):
        with self.store.tx() as con:
            value = self.owned(con, 'agent_workspaces', ref, owner, live=True)
            if self.busy(con, ref):
                raise Conflict('Workspace busy')
            con.execute("UPDATE workspace_snapshots SET files_json='{}',size=0 WHERE workspace_id=?", (ref,))
            con.execute("UPDATE agent_workspaces SET state='DELETED' WHERE id=?", (ref,))
            self.audit(con, value, 'DELETED')
            return {'deleted': True}

    def revision(self, owner, version, workspace, config, memory_binding=None, mcp_binding=None, model_binding=None):
        config = dict(config)
        if set(config) != {'runtime_kind','required_isolation','timeout_seconds'}:
            raise ValueError('Invalid service config fields')
        container = config['runtime_kind'] == 'container'
        if (container and config['required_isolation'] != 'any') or (not container and config['required_isolation'] not in ('dedicated_kernel','full_system')):
            from .planner import PlanningError
            raise PlanningError('Container requires explicit shared-kernel policy; other BYO requires independent kernel')
        with self.store.tx() as con:
            version_row = self.owned(con, 'agent_versions', version, owner)
            self.owned(con, 'agent_workspaces', workspace, owner, live=True)
            if container:
                from .container_trust import approve
                config['_container_approval'] = approve(owner, version_row, self.version_dependency(con,version))
            from .planner import plan
            plan({**config, 'task_kind':'byo_agent'})
            self.quota(con, 'agent_service_revisions', owner, 32)
            ref = 'srvrev-' + uuid.uuid4().hex
            con.execute('INSERT INTO agent_service_revisions VALUES(?,?,?,?,?,?)',
                        (ref, owner, version, workspace, packed(config), time.time()))
            if memory_binding is not None:
                from .capabilities import Capabilities
                Capabilities.bind(con, owner, ref, memory_binding)
            from .external_capabilities import ExternalCapabilities
            for kind, binding in [('mcp',mcp_binding),('model',model_binding)]:
                if binding is not None:ExternalCapabilities.bind(con,owner,ref,kind,binding)
            return self.owned(con, 'agent_service_revisions', ref, owner)

    def submit(self, owner, revision, expected, input_value, key, session_id=None):
        packed(input_value)
        with self.store.tx() as con:
            service = self.owned(con, 'agent_service_revisions', revision, owner)
            version = self.owned(con, 'agent_versions', service['version_id'], owner)
            if version['protocol'] != PROTOCOL:
                raise ValueError('Conversation versions require the v2 turn path')
            config = json.loads(service['config_json'])
            request = {**config, 'task_kind': 'byo_agent', 'startup_delay_seconds': 0,
                       'product_execution_ref': '', 'input': input_value,
                       '_agent': {'version_id': version['id'], 'sha256': version['sha256'], 'protocol': PROTOCOL,
                                  'service_revision_id': revision, 'workspace_id': service['workspace_id'], 'workspace_revision': expected}}
            from .capabilities import Capabilities
            memory_binding = Capabilities.binding(con, revision)
            if memory_binding is not None:
                request['_agent']['memory_binding'] = memory_binding
            from .external_capabilities import ExternalCapabilities
            for kind in ('mcp','model'):
                binding=ExternalCapabilities.binding(con,revision,kind)
                if binding is not None:request['_agent'][kind+'_binding']=binding
            if session_id is not None:
                request['_agent']['session_id']=session_id
            dependency = self.version_dependency(con, version['id'])
            if dependency['dependency_profile'] != 'stdlib-v1':
                request['_agent'].update(dependency)
            if request['_agent'].get('model_binding'):request['_agent']['model_mode']='real_model'
            # Resolve retries before current workspace/busy state: a finished call remains idempotent.
            if con.execute('SELECT 1 FROM infra_executions WHERE user_id=? AND idem_key=?', (owner, key)).fetchone():
                return self.store.submit_in_tx(con, owner, request, key)
            if session_id is not None:
                session=self.owned(con,'agent_sessions',session_id,owner,live=True)
                if session['workspace_id']!=service['workspace_id']:raise ValueError('Session workspace mismatch')
            workspace = self.owned(con, 'agent_workspaces', service['workspace_id'], owner, live=True)
            if workspace['revision'] != expected:
                raise Conflict('Workspace revision conflict')
            if self.busy(con, workspace['id']):
                raise Conflict('Workspace busy')
            return self.store.submit_in_tx(con, owner, request, key)

    def prepare(self, execution):
        from .container_trust import enforce_execution
        enforce_execution(execution)
        request = json.loads(execution['request_json'])
        refs = request['_agent']
        if refs.get('protocol') != PROTOCOL:
            raise ValueError('Conversation execution requires the v2 Runner')
        with self.store.tx() as con:
            version = self.owned(con, 'agent_versions', refs['version_id'], execution['user_id'])
            if version['protocol'] != PROTOCOL:
                raise ValueError('Stored version requires the v2 Runner')
            dependency = self.version_dependency(con, version['id'])
            if refs.get('dependency_profile','stdlib-v1') != dependency['dependency_profile'] or refs.get('dependency_sha256') != dependency['dependency_sha256']:
                raise ValueError('Execution dependency binding mismatch')
            workspace = self.owned(con, 'agent_workspaces', refs['workspace_id'], execution['user_id'], live=True)
            snap = con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?', (workspace['id'], refs['workspace_revision'])).fetchone()
            if snap is None:
                raise Conflict('Workspace snapshot missing')
        source = base64.b64decode(version['source_b64'], validate=True)
        if hashlib.sha256(source).hexdigest() != refs['sha256']:
            raise ValueError('Agent version integrity failure')
        context = {'protocol': PROTOCOL, 'execution_id': execution['id'], 'version_sha256': refs['sha256'],
                   'input': request['input'], 'workspace': {'path': '/workspace/data', 'revision': refs['workspace_revision']}}
        if refs.get('memory_binding'):
            context['capabilities'] = {'memory': {'operations': refs['memory_binding']['operations'], 'client_path': '/workspace/capability_client.py', 'max_calls': 16}}
        for kind in ('mcp','model'):
            if refs.get(kind+'_binding'):
                context.setdefault('capabilities',{})[kind]={'client_path':'/workspace/capability_client.py'}
        if refs.get('session_id'):context['session_id']=refs['session_id']
        if dependency['dependency_profile']!='stdlib-v1':
            context['dependencies'] = {**dependency,'model_mode':refs.get('model_mode',dependency.get('model_mode'))}
        return source, context, json.loads(snap['files_json'])

    def complete(self, execution, result, files, commit, log):
        from .container_trust import enforce_execution
        enforce_execution(execution)
        request = json.loads(execution['request_json']); refs = request['_agent']
        packed(result)
        with self.store.tx() as con:
            row = con.execute('SELECT state,cancel_requested FROM infra_executions WHERE id=?', (execution['id'],)).fetchone()
            if row['cancel_requested']:
                return False
            if row['state'] != 'COLLECTING':
                raise Conflict('Execution not collecting')
            workspace = self.owned(con, 'agent_workspaces', refs['workspace_id'], execution['user_id'], live=True)
            revision = self.snapshot(con, workspace, files, refs['workspace_revision'], execution['id']) if commit else workspace['revision']
            summary = {'workspace_id': workspace['id'], 'base_revision': refs['workspace_revision'], 'revision': revision, 'committed': commit}
            result_record = {'protocol': PROTOCOL, 'version_sha256': refs['sha256'], 'result': result}
            if refs.get('dependency_profile'):
                result_record.update({key:refs[key] for key in ('dependency_profile','dependency_sha256','model_mode')})
            outputs = {'result.json': (packed(result_record, 20000)+'\n').encode(),
                       'workspace-commit.json': (packed(summary)+'\n').encode()}
            folder = self.store.root / 'artifacts' / execution['id']; folder.mkdir(parents=True, exist_ok=True)
            for name, data in outputs.items():
                target = folder / name; temp = folder / (name + '.tmp'); temp.write_bytes(data); temp.replace(target)
                con.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',
                            ('art-'+uuid.uuid4().hex, execution['id'], name, str(target.relative_to(self.store.root)), len(data), hashlib.sha256(data).hexdigest(), time.time()))
            now = time.time()
            con.execute("UPDATE runtime_jobs SET state='SUCCEEDED',exit_code=0,log=?,finished_at=? WHERE execution_id=?", (log[:65536], now, execution['id']))
            con.execute("UPDATE infra_executions SET state='SUCCEEDED',error=NULL,updated_at=? WHERE id=?", (now, execution['id']))
            self.store.event(con, execution['id'], 'WORKSPACE_RESULT', packed(summary))
            self.store.event(con, execution['id'], 'SUCCEEDED')
        return True
