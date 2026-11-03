"""Persistent v2 conversations. Existing v1 entry points do not accept these turns."""
import base64
import hashlib
import json
import re
import time
import uuid

from .agent_domain import AgentDomain, Missing, Quota, packed, files_checked
from .capabilities import Capabilities
from .conversation_protocol import (PROTOCOL, build_context, validate_context, validate_output,
                                    input_value, text, encode, SYSTEM_BYTES, CONTEXT_BYTES)
from .db import Conflict, TERMINAL
from .external_capabilities import ExternalCapabilities
from .products import Products, TransactionStore, require
from .sessions import Sessions

SCHEMA = '''
CREATE TABLE IF NOT EXISTS conversation_versions(
 version_id TEXT PRIMARY KEY REFERENCES agent_versions(id),input_mode TEXT NOT NULL,prompt_mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversation_publications(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),product_id TEXT NOT NULL REFERENCES agent_products(id),
 version_id TEXT NOT NULL REFERENCES agent_versions(id),snapshot_json TEXT NOT NULL,policy_json TEXT NOT NULL,
 state TEXT NOT NULL,revision INTEGER NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS conversations(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),publication_id TEXT NOT NULL REFERENCES conversation_publications(id),
 workspace_id TEXT UNIQUE NOT NULL REFERENCES agent_workspaces(id),session_id TEXT UNIQUE NOT NULL REFERENCES agent_sessions(id),
 memory_id TEXT UNIQUE REFERENCES memory_namespaces(id),revision_id TEXT UNIQUE NOT NULL REFERENCES agent_service_revisions(id),
 state TEXT NOT NULL,version INTEGER NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS conversation_turns(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),conversation_id TEXT NOT NULL REFERENCES conversations(id),
 idem_key TEXT NOT NULL,request_hash TEXT NOT NULL,input_json TEXT NOT NULL,context_json TEXT NOT NULL,
 execution_id TEXT UNIQUE NOT NULL REFERENCES infra_executions(id),state TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,
 UNIQUE(owner,conversation_id,idem_key));
CREATE UNIQUE INDEX IF NOT EXISTS conversation_one_active ON conversation_turns(conversation_id) WHERE state='ACTIVE';
CREATE TABLE IF NOT EXISTS conversation_messages(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,conversation_id TEXT NOT NULL REFERENCES conversations(id),
 turn_id TEXT NOT NULL REFERENCES conversation_turns(id),role TEXT NOT NULL,content_json TEXT NOT NULL,created_at REAL NOT NULL,
 UNIQUE(turn_id,role));
CREATE TABLE IF NOT EXISTS conversation_results(
 execution_id TEXT PRIMARY KEY REFERENCES infra_executions(id),output_json TEXT NOT NULL,artifacts_json TEXT NOT NULL,created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS conversation_owner ON conversations(owner,created_at);
CREATE INDEX IF NOT EXISTS conversation_turn_order ON conversation_turns(conversation_id,created_at,id);
CREATE INDEX IF NOT EXISTS conversation_message_order ON conversation_messages(conversation_id,seq);
'''


def identifier(prefix):
    return prefix + '-' + uuid.uuid4().hex


def key_checked(key):
    if type(key) is not str or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
        raise ValueError('Invalid idempotency key')


def canonical(value, maximum=16000):
    # Match wire semantics while keeping semantic object key order irrelevant to retries.
    encode(value, maximum)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


class Conversations:
    def __init__(self, store):
        self.store = store

    def register(self, owner, payload, key):
        if set(payload) != {'name', 'source_b64', 'sha256', 'dependency_profile', 'input_mode', 'prompt_mode'}:
            raise ValueError('Invalid registration fields')
        text(payload['name'], 240)
        if len(payload['name']) > 80 or payload['input_mode'] not in ('text', 'json') or payload['prompt_mode'] not in ('code', 'external'):
            raise ValueError('Invalid conversation declaration')
        def action(con):
            AgentDomain.quota(con, 'agent_products', owner, 4)
            domain = AgentDomain(TransactionStore(con))
            asset = domain.asset(owner, payload['name'])
            version = domain.version(owner, asset['id'], payload['source_b64'], payload['sha256'], PROTOCOL, payload['dependency_profile'])
            con.execute('INSERT INTO conversation_versions VALUES(?,?,?)',
                        (version['id'], payload['input_mode'], payload['prompt_mode']))
            ref = identifier('agent')
            con.execute('INSERT INTO agent_products VALUES(?,?,?,?,?,?)',
                        (ref, owner, payload['name'], asset['id'], version['id'], time.time()))
            return Products.product(con, owner, ref) | {'protocol': PROTOCOL, 'input_mode': payload['input_mode'], 'prompt_mode': payload['prompt_mode']}
        return Products(self.store).mutation(owner, 'register-v2', key, payload, 'register', action)

    @staticmethod
    def publication(con, owner, ref):
        value = AgentDomain.owned(con, 'conversation_publications', ref, owner)
        value['snapshot'] = json.loads(value.pop('snapshot_json'))
        value['policy'] = json.loads(value.pop('policy_json'))
        value['name']=con.execute('SELECT name FROM agent_products WHERE id=?',(value['product_id'],)).fetchone()[0]
        release=con.execute('SELECT draft_id,draft_revision,purpose FROM draft_releases WHERE publication_id=?',(ref,)).fetchone()
        value['release']=dict(release) if release else None
        from .harness_bindings import load, describe
        harness = load(con, owner, ref, check_runtime=False)
        if harness:
            value['harness'] = describe(harness)
        return value

    def publish(self, owner, product_id, policy, system, key, harness=None):
        from .publication_policy import validate_policy
        validate_policy(policy)
        kind=policy['runtime_kind']
        text(system, SYSTEM_BYTES, empty=True)
        payload = {'product_id': product_id, 'policy': policy, 'system': system}
        if harness is not None:
            payload['harness'] = harness
        def action(con):
            product = Products.product(con, owner, product_id)
            if con.execute("SELECT 1 FROM agent_drafts WHERE product_id=? AND state!='ACTIVE'",(product_id,)).fetchone():raise Conflict('Agent draft is archived or deleted')
            if con.execute('SELECT 1 FROM product_lifecycle WHERE id=?',(product_id,)).fetchone():raise Conflict('Agent is archived or deleted')
            from .lifecycle import Lifecycle
            Lifecycle.available(con,product_id)
            version = AgentDomain.owned(con, 'agent_versions', product['version_id'], owner)
            declaration = con.execute('SELECT * FROM conversation_versions WHERE version_id=?', (version['id'],)).fetchone()
            if version['protocol'] != PROTOCOL or declaration is None:
                raise ValueError('Version has no conversation contract')
            if declaration['prompt_mode'] == 'code' and system:
                raise ValueError('Code prompt mode cannot contain external instructions')
            Products.publication_quota(con, owner)
            config = {'runtime_kind': kind, 'required_isolation': 'any' if kind == 'container' else 'dedicated_kernel', 'timeout_seconds': policy['timeout_seconds']}
            if kind == 'container':
                from .container_trust import approve
                config['_container_approval']=approve(owner, version, AgentDomain.version_dependency(con, version['id']))
            from .planner import plan
            plan(config | {'task_kind': 'byo_agent'})
            if policy['model']:
                require(con, owner, 'model:deepseek-anthropic-v1')
            snapshot = {'agent_version': 'sha256:' + version['sha256'], 'input_mode': declaration['input_mode'],
                        'prompt_mode': declaration['prompt_mode'], 'system': system, 'loop': 'byo'}
            loop = con.execute('SELECT loop FROM version_loop WHERE version_id=?', (version['id'],)).fetchone()
            if loop is not None:snapshot['loop']=loop['loop']
            from .harness_bindings import freeze, persist
            bundle = freeze(con, owner, version, snapshot['loop'], policy, harness, product_id=product_id) if harness is not None else None
            if bundle and bundle.get('skills'):
                from .skill_bindings import compose
                snapshot['system']=compose(system,bundle['skills'])
            ref = identifier('pubv2')
            con.execute("INSERT INTO conversation_publications VALUES(?,?,?,?,?,?,'ONLINE',0,?)",
                        (ref, owner, product_id, version['id'], canonical(snapshot), canonical(policy), time.time()))
            if bundle:
                persist(con, owner, ref, bundle)
            return self.publication(con, owner, ref)
        return Products(self.store).mutation(owner, 'publish-v2:' + product_id, key, payload, 'publish', action)

    def create(self, owner, publication_id, key):
        def action(con):
            pub = self.publication(con, owner, publication_id)
            if pub['state'] != 'ONLINE':
                raise Conflict('Publication is offline')
            from .harness_bindings import check_publication
            harness=check_publication(con, owner, pub)
            AgentDomain.quota(con, 'conversations', owner, 8, active=True)
            view = TransactionStore(con)
            domain = AgentDomain(view)
            workspace = domain.workspace(owner, 'Conversation')
            policy = pub['policy']
            memory = Capabilities(view).create(owner, 'Conversation') if policy['memory_operations'] else None
            session = Sessions(view).create(owner, 'Conversation', workspace['id'])
            kind = policy['runtime_kind']
            revision = domain.revision(owner, pub['version_id'], workspace['id'],
                {'runtime_kind': kind, 'required_isolation': 'any' if kind == 'container' else 'dedicated_kernel', 'timeout_seconds': policy['timeout_seconds']},
                {'namespace_id': memory['id'], 'operations': policy['memory_operations']} if memory else None,
                {'server_id': 'runtime-docs-v1', 'tools': policy['mcp_tools']} if policy['mcp_tools'] else None,
                {'connection_id': 'deepseek-anthropic-v1'} if policy['model'] else None)
            from .mcp_remote_bindings import bind_conversation
            bind_conversation(con,revision['id'],harness.get('remote_mcp') if harness else None)
            from .long_memory_bindings import bind_conversation as bind_long_memory
            bind_long_memory(con,revision['id'],harness.get('memory_longterm') if harness else None)
            from .business_bindings import bind_conversation as bind_business
            bind_business(con,revision['id'],harness.get('business_mcp') if harness else None)
            ref = identifier('conv')
            con.execute("INSERT INTO conversations VALUES(?,?,?,?,?,?,?,'ACTIVE',0,?)",
                        (ref, owner, publication_id, workspace['id'], session['id'], memory['id'] if memory else None, revision['id'], time.time()))
            return AgentDomain.owned(con, 'conversations', ref, owner)
        return Products(self.store).mutation(owner, 'conversation-create:' + publication_id, key,
                                            {'publication_id': publication_id}, 'invoke', action)

    @staticmethod
    def turn(con, owner, ref):
        turn = AgentDomain.owned(con, 'conversation_turns', ref, owner)
        return {k: turn[k] for k in ('id', 'conversation_id', 'execution_id', 'state', 'created_at', 'updated_at')}

    def _reconcile(self, con, conversation):
        """Repair terminal turns from durable success receipts; never execute again."""
        turns = con.execute("SELECT t.*, e.state AS execution_state FROM conversation_turns t JOIN infra_executions e ON e.id=t.execution_id WHERE t.conversation_id=? AND t.state='ACTIVE'", (conversation['id'],)).fetchall()
        for turn in turns:
            state = turn['execution_state']
            if state not in TERMINAL:
                continue
            if state == 'SUCCEEDED':
                receipt = con.execute('SELECT * FROM conversation_results WHERE execution_id=?', (turn['execution_id'],)).fetchone()
                if receipt is None:
                    raise Conflict('Successful execution receipt is missing; operator reconciliation required')
                output = validate_output(json.loads(receipt['output_json']))
                con.execute("INSERT OR IGNORE INTO conversation_messages(conversation_id,turn_id,role,content_json,created_at) VALUES(?,?,'assistant',?,?)",
                            (conversation['id'], turn['id'], canonical({'text': output['assistant_message'], 'result': output['result'], 'artifacts': json.loads(receipt['artifacts_json'])}, 65536), time.time()))
            con.execute('UPDATE conversation_turns SET state=?,updated_at=? WHERE id=?', (state, time.time(), turn['id']))
            con.execute('UPDATE conversations SET version=version+1 WHERE id=?', (conversation['id'],))

    def get(self, owner, ref, *, after_seq=0, limit=10):
        if type(after_seq) is not int or after_seq < 0 or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Invalid message cursor")
        with self.store.tx() as con:
            conversation = AgentDomain.owned(con, 'conversations', ref, owner)
            self._reconcile(con, conversation)
            conversation = AgentDomain.owned(con, 'conversations', ref, owner)
            conversation['publication'] = self.publication(con, owner, conversation['publication_id'])
            origin=con.execute('SELECT m.deployment_id,m.generation,d.name,d.state FROM deployment_conversations m JOIN deployments d ON d.id=m.deployment_id WHERE m.conversation_id=? AND m.owner=? AND d.owner=?',(ref,owner,owner)).fetchone()
            conversation['deployment_origin']=(dict(origin)|{'endpoint_path':'/agentone/v4/endpoints/'+origin['deployment_id']}) if origin else None
            conversation['turns'] = [self.turn(con, owner, row[0]) for row in con.execute("SELECT t.id FROM conversation_turns t JOIN conversation_messages m ON m.turn_id=t.id AND m.role='user' WHERE t.conversation_id=? ORDER BY m.seq", (ref,)).fetchall()]
            rows = con.execute('SELECT * FROM conversation_messages WHERE conversation_id=? AND seq>? ORDER BY seq LIMIT ?', (ref, after_seq, limit + 1)).fetchall()
            conversation['messages'] = [{'seq': m['seq'], 'turn_id': m['turn_id'], 'role': m['role'], 'content': json.loads(m['content_json'])} for m in rows[:limit]]
            conversation['has_more'] = len(rows) > limit
            conversation['next_cursor'] = rows[min(len(rows), limit) - 1]['seq'] if rows else after_seq
            return conversation

    def _bindings(self, con, owner, revision):
        result = {}
        memory = Capabilities.binding(con, revision)
        if memory:
            row = con.execute('SELECT state FROM memory_bindings WHERE revision_id=?', (revision,)).fetchone()
            if row['state'] != 'ACTIVE':
                raise Conflict('Memory binding revoked')
            AgentDomain.owned(con, 'memory_namespaces', memory['namespace_id'], owner, live=True)
            result['memory_binding'] = memory
        for kind in ('mcp', 'model','mcp_remote','memory_longterm','mcp_business'):
            binding = ExternalCapabilities.binding(con, revision, kind)
            if binding:
                row = con.execute('SELECT state FROM external_bindings WHERE revision_id=? AND kind=?', (revision, kind)).fetchone()
                if row['state'] != 'ACTIVE':
                    raise Conflict('Capability binding revoked')
                if kind == 'model':
                    require(con, owner, 'model:deepseek-anthropic-v1')
                result[kind + '_binding'] = binding
        return result

    def submit(self, owner, ref, payload, key):
        key_checked(key)
        if type(payload) is not dict or set(payload) != {'expected_version', 'expected_workspace_revision', 'input'}:
            raise ValueError('Invalid turn fields')
        if any(type(payload[k]) is not int or payload[k] < 0 for k in ('expected_version', 'expected_workspace_revision')):
            raise ValueError('Invalid expected version')
        digest = hashlib.sha256(canonical(payload, 12000).encode()).hexdigest()
        with self.store.tx() as con:
            require(con, owner, 'invoke')
            conversation = AgentDomain.owned(con, 'conversations', ref, owner, live=True)
            old = con.execute('SELECT * FROM conversation_turns WHERE owner=? AND conversation_id=? AND idem_key=?', (owner, ref, key)).fetchone()
            if old:
                if old['request_hash'] != digest:
                    raise Conflict('Idempotency key reused with different content')
                self._reconcile(con, conversation)
                return self.turn(con, owner, old['id'])
            self._reconcile(con, conversation)
            conversation = AgentDomain.owned(con, 'conversations', ref, owner, live=True)
            pub = self.publication(con, owner, conversation['publication_id'])
            if pub['state'] != 'ONLINE':
                raise Conflict('Publication is offline')
            from .harness_bindings import check_publication, imported_files
            harness = check_publication(con, owner, pub)
            if conversation['version'] != payload['expected_version']:
                raise Conflict('Conversation version changed')
            if con.execute("SELECT 1 FROM conversation_turns WHERE conversation_id=? AND state='ACTIVE'", (ref,)).fetchone():
                raise Conflict('Conversation busy')
            service = AgentDomain.owned(con, 'agent_service_revisions', conversation['revision_id'], owner)
            version = AgentDomain.owned(con, 'agent_versions', pub['version_id'], owner)
            if version['protocol'] != PROTOCOL or service['version_id'] != version['id']:
                raise ValueError('Conversation version binding mismatch')
            workspace = AgentDomain.owned(con, 'agent_workspaces', conversation['workspace_id'], owner, live=True)
            AgentDomain.owned(con, 'agent_sessions', conversation['session_id'], owner, live=True)
            if workspace['revision'] != payload['expected_workspace_revision'] or AgentDomain.busy(con, workspace['id']):
                raise Conflict('Workspace changed or is busy')
            if con.execute('SELECT count(*) FROM conversation_turns WHERE conversation_id=?', (ref,)).fetchone()[0] >= 64:
                raise Quota('Turn attempt limit reached; start a new conversation')
            input_value(payload['input'], pub['snapshot']['input_mode'])
            previous = []
            for row in con.execute("SELECT t.state,t.input_json,r.output_json,r.artifacts_json FROM conversation_turns t JOIN conversation_messages m ON m.turn_id=t.id AND m.role='user' LEFT JOIN conversation_results r ON r.execution_id=t.execution_id WHERE t.conversation_id=? ORDER BY m.seq", (ref,)).fetchall():
                item = {'state': row['state'], 'input': json.loads(row['input_json'])}
                if row['state'] == 'SUCCEEDED':
                    if row['output_json'] is None:
                        raise Conflict('Successful turn has no receipt')
                    item.update(output=json.loads(row['output_json']), artifacts=json.loads(row['artifacts_json']))
                previous.append(item)
            turn_id = identifier('turn')
            config = json.loads(service['config_json'])
            from .planner import plan
            selected = plan(config | {'task_kind': 'byo_agent'})
            snap = con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?', (workspace['id'], workspace['revision'])).fetchone()
            if snap is None:
                raise Conflict('Workspace snapshot missing')
            attachments = [{'name': name, 'workspace_revision': workspace['revision'], 'sha256': hashlib.sha256(base64.b64decode(value, validate=True)).hexdigest()} for name, value in imported_files(harness,json.loads(snap['files_json'])).items()]
            base = {'protocol': PROTOCOL, 'conversation_id': ref, 'turn_id': turn_id,
                    'execution_id': 'pending', 'publication_id': pub['id'],
                    'snapshot': pub['snapshot'] | {'runtime_kind': selected['runtime_kind']},
                    'workspace': {'id': workspace['id'], 'revision': workspace['revision'], 'path': '/workspace/data'},
                    'input': payload['input'], 'attachments': attachments}
            context = build_context(base, previous)
            refs = {'version_id': version['id'], 'sha256': version['sha256'], 'protocol': PROTOCOL,
                    'service_revision_id': service['id'], 'workspace_id': workspace['id'], 'workspace_revision': workspace['revision'],
                    'session_id': conversation['session_id'], **AgentDomain.version_dependency(con, version['id']),
                    **self._bindings(con, owner, service['id'])}
            request = config | {'task_kind': 'byo_agent', 'startup_delay_seconds': 0, 'product_execution_ref': '',
                                'input': payload['input'], '_agent': refs,
                                '_conversation': {'conversation_id': ref, 'turn_id': turn_id}}
            if harness:
                refs['harness_sha256'] = harness['binding_sha256']
                request['_harness_main'] = {k:harness['main'][k] for k in ('provider_id','template_id')}
            scoped = 'conversation:' + hashlib.sha256((ref + ':' + key).encode()).hexdigest()
            eid = self.store.submit_in_tx(con, owner, request, scoped)
            context['execution_id'] = eid
            context = validate_context(context)
            now = time.time()
            con.execute("INSERT INTO conversation_turns VALUES(?,?,?,?,?,?,?,?,'ACTIVE',?,?)",
                        (turn_id, owner, ref, key, digest, canonical(payload['input']), canonical(context, CONTEXT_BYTES), eid, now, now))
            con.execute("INSERT INTO conversation_messages(conversation_id,turn_id,role,content_json,created_at) VALUES(?,?,'user',?,?)",
                        (ref, turn_id, canonical(payload['input']), now))
            con.execute('UPDATE conversations SET version=version+1 WHERE id=?', (ref,))
            return self.turn(con, owner, turn_id)

    def set_online(self, owner, ref, expected_revision, online):
        if type(online) is not bool or type(expected_revision) is not int:
            raise ValueError('Invalid lifecycle request')
        with self.store.tx() as con:
            require(con, owner, 'publish')
            pub = self.publication(con, owner, ref)
            if pub['revision'] != expected_revision:
                raise Conflict('Publication revision changed')
            if pub['state']=='ARCHIVED':raise Conflict('Archived publication cannot change online status')
            if online and con.execute("SELECT 1 FROM agent_drafts WHERE product_id=? AND state!='ACTIVE'",(pub['product_id'],)).fetchone():raise Conflict('Agent is archived or deleted')
            if online and con.execute('SELECT 1 FROM product_lifecycle WHERE id=?',(pub['product_id'],)).fetchone():raise Conflict('Agent is archived or deleted')
            if online:
                from .lifecycle import Lifecycle
                Lifecycle.available(con,pub['product_id'])
            state = 'ONLINE' if online else 'OFFLINE'
            con.execute('UPDATE conversation_publications SET state=?,revision=revision+1 WHERE id=?', (state, ref))
            return self.publication(con, owner, ref)

    def complete(self, execution, output, files, log):
        """Called by the v2 collector only; commit workspace/result/messages once."""
        from .container_trust import enforce_execution
        enforce_execution(execution)
        output = validate_output(output)
        files, _ = files_checked(files)
        commit = 'workspace_commit' in output
        if set(files) != set(output.get('workspace_commit', {}).get('files', [])):
            raise ValueError('Collected files do not match output commit')
        request = json.loads(execution['request_json'])
        marker = request.get('_conversation', {})
        refs = request['_agent']
        with self.store.tx() as con:
            live = con.execute('SELECT * FROM infra_executions WHERE id=? AND user_id=?', (execution['id'], execution['user_id'])).fetchone()
            if live is None or live['request_json'] != execution['request_json'] or refs['protocol'] != PROTOCOL:
                raise ValueError('Execution binding mismatch')
            from .harness_bindings import execution_bundle, operations
            harness = execution_bundle(con, live)
            if harness and files and 'write_file' not in operations(harness,'workspace'):
                raise ValueError('Harness does not permit persistent Workspace output')
            conversation = AgentDomain.owned(con, 'conversations', marker['conversation_id'], execution['user_id'])
            turn = AgentDomain.owned(con, 'conversation_turns', marker['turn_id'], execution['user_id'])
            if turn['conversation_id'] != conversation['id'] or turn['execution_id'] != execution['id'] or refs['workspace_id'] != conversation['workspace_id']:
                raise ValueError('Turn execution binding mismatch')
            old = con.execute('SELECT output_json FROM conversation_results WHERE execution_id=?', (execution['id'],)).fetchone()
            if old:
                if live['state'] != 'SUCCEEDED':
                    raise Conflict('Success receipt and execution state disagree')
                if old['output_json'] != canonical(output, 32768):
                    raise Conflict('Success receipt differs from collected output')
                self._reconcile(con, conversation)
                return True
            if live['cancel_requested']:
                return False
            if live['state'] != 'COLLECTING' or turn['state'] != 'ACTIVE':
                raise Conflict('Turn is not collecting')
            workspace = AgentDomain.owned(con, 'agent_workspaces', conversation['workspace_id'], execution['user_id'], live=True)
            if workspace['revision'] != refs['workspace_revision']:
                raise Conflict('Workspace revision changed')
            revision = workspace['revision']
            if commit:
                snapshot = con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?', (workspace['id'], revision)).fetchone()
                if snapshot is None:
                    raise Conflict('Workspace snapshot missing')
                # V2 commits update named files; an unrelated input CSV is retained.
                merged = json.loads(snapshot['files_json']) | files
                revision = AgentDomain(TransactionStore(con)).snapshot(con, workspace, merged, revision, execution['id'])
            summary = {'workspace_id': workspace['id'], 'base_revision': refs['workspace_revision'], 'revision': revision, 'committed': commit}
            outputs = {'result.json': (canonical(output, 32768) + '\n').encode(),
                       'workspace-commit.json': (canonical(summary) + '\n').encode()}
            folder = self.store.root / 'artifacts' / execution['id']
            folder.mkdir(parents=True, exist_ok=True)
            artifacts = []
            for name, data in outputs.items():
                target = folder / name
                temporary = folder / (name + '.tmp')
                temporary.write_bytes(data); temporary.replace(target)
                sha = hashlib.sha256(data).hexdigest()
                aid = identifier('art')
                con.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',
                            (aid, execution['id'], name, str(target.relative_to(self.store.root)), len(data), sha, time.time()))
                artifacts.append({'name': name, 'sha256': sha})
            con.execute('INSERT INTO conversation_results VALUES(?,?,?,?)',
                        (execution['id'], canonical(output, 32768), canonical(artifacts), time.time()))
            now = time.time()
            con.execute("UPDATE runtime_jobs SET state='SUCCEEDED',exit_code=0,log=?,finished_at=? WHERE execution_id=?", (log[:65536], now, execution['id']))
            con.execute("UPDATE infra_executions SET state='SUCCEEDED',error=NULL,updated_at=? WHERE id=?", (now, execution['id']))
            self.store.event(con, execution['id'], 'WORKSPACE_RESULT', canonical(summary))
            self.store.event(con, execution['id'], 'SUCCEEDED')
            self._reconcile(con, conversation)
            return True

    def cancel(self, owner, conversation_id, turn_id):
        with self.store.tx() as con:
            require(con, owner, 'invoke')
            AgentDomain.owned(con, 'conversations', conversation_id, owner)
            turn = AgentDomain.owned(con, 'conversation_turns', turn_id, owner)
            if turn['conversation_id'] != conversation_id:
                raise Missing('Turn not found')
            eid = turn['execution_id']
        self.store.cancel(eid)
        with self.store.tx() as con:
            conversation = AgentDomain.owned(con, 'conversations', conversation_id, owner)
            self._reconcile(con, conversation)
            return self.turn(con, owner, turn_id)

    def prepare(self, execution):
        """Verify persisted context and snapshot before copying source to guest."""
        from .container_trust import enforce_execution
        enforce_execution(execution)
        request = json.loads(execution['request_json'])
        marker = request.get('_conversation', {})
        refs = request.get('_agent', {})
        if refs.get('protocol') != PROTOCOL:
            raise ValueError('Unsupported conversation protocol')
        owner = execution['user_id']
        with self.store.tx() as con:
            live = con.execute('SELECT * FROM infra_executions WHERE id=? AND user_id=?', (execution['id'], owner)).fetchone()
            if live is None or live['request_json'] != execution['request_json'] or live['cancel_requested'] or live['state'] not in ('PROVISIONING', 'RUNNING'):
                raise Conflict('Execution is not authorized to prepare')
            from .harness_bindings import execution_bundle, imported_files, guest_description
            harness = execution_bundle(con, live)
            require(con, owner, 'invoke')
            conversation = AgentDomain.owned(con, 'conversations', marker['conversation_id'], owner, live=True)
            turn = AgentDomain.owned(con, 'conversation_turns', marker['turn_id'], owner)
            if turn['conversation_id'] != conversation['id'] or turn['execution_id'] != execution['id'] or turn['state'] != 'ACTIVE':
                raise ValueError('Conversation execution binding mismatch')
            service = AgentDomain.owned(con, 'agent_service_revisions', conversation['revision_id'], owner)
            session = AgentDomain.owned(con, 'agent_sessions', conversation['session_id'], owner, live=True)
            pub = self.publication(con, owner, conversation['publication_id'])
            version = AgentDomain.owned(con, 'agent_versions', pub['version_id'], owner)
            expected = {'service_revision_id': service['id'], 'session_id': session['id'], 'workspace_id': conversation['workspace_id'],
                        'version_id': version['id'], 'sha256': version['sha256']}
            if any(refs.get(k) != v for k, v in expected.items()) or service['version_id'] != version['id'] or service['workspace_id'] != conversation['workspace_id'] or session['workspace_id'] != conversation['workspace_id'] or version['protocol'] != PROTOCOL:
                raise ValueError('Conversation resource binding mismatch')
            dependency = AgentDomain.version_dependency(con, version['id'])
            if any(refs.get(k) != v for k, v in dependency.items()):
                raise ValueError('Conversation dependency binding mismatch')
            bindings = self._bindings(con, owner, service['id'])
            if any(refs.get(k) != bindings.get(k) for k in ('memory_binding', 'mcp_binding', 'model_binding','mcp_remote_binding','memory_longterm_binding','mcp_business_binding')):
                raise ValueError('Conversation capability binding mismatch')
            workspace = AgentDomain.owned(con, 'agent_workspaces', conversation['workspace_id'], owner, live=True)
            if workspace['revision'] != refs['workspace_revision']:
                raise Conflict('Workspace changed after turn admission')
            row = con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?', (workspace['id'], refs['workspace_revision'])).fetchone()
            if row is None:
                raise Conflict('Conversation file snapshot missing')
            files = json.loads(row['files_json'])
            files = imported_files(harness, files)
            context = validate_context(json.loads(turn['context_json']))
            for key, value in {'execution_id': execution['id'], 'conversation_id': conversation['id'], 'turn_id': turn['id'], 'publication_id': pub['id']}.items():
                if context[key] != value:
                    raise ValueError('Frozen context identity mismatch')
            if context['workspace'] != {'id': workspace['id'], 'path': '/workspace/data', 'revision': refs['workspace_revision']} or context['snapshot']['agent_version'] != 'sha256:' + version['sha256']:
                raise ValueError('Frozen context version mismatch')
            actual = {name: hashlib.sha256(base64.b64decode(value, validate=True)).hexdigest() for name, value in files.items()}
            if actual != {item['name']: item['sha256'] for item in context['attachments']}:
                raise ValueError('Conversation file snapshot integrity failure')
            source = base64.b64decode(version['source_b64'], validate=True)
            if hashlib.sha256(source).hexdigest() != refs['sha256']:
                raise ValueError('Conversation source integrity failure')
            for kind in ('memory', 'mcp', 'model'):
                if kind + '_binding' in bindings:
                    description = {'client_path': '/workspace/capability_client.py'}
                    if kind == 'memory':
                        description.update(operations=bindings['memory_binding']['operations'], max_calls=24)
                    context.setdefault('capabilities', {})[kind] = description
            if dependency['dependency_profile'] != 'stdlib-v1':
                context['dependencies'] = dependency | {'model_mode': 'real_model' if bindings.get('model_binding') else dependency['model_mode']}
            if harness:
                context['harness'] = guest_description(harness)
                if harness.get('memory_longterm'):
                    context.setdefault('capabilities',{})['memory_longterm']={'client_path':'/workspace/capability_client.py','operations':harness['memory_longterm']['operations'],'max_calls':24}
                if harness.get('remote_mcp'):
                    context.setdefault('capabilities',{})['mcp_remote']={'client_path':'/workspace/capability_client.py','operations':harness['remote_mcp']['operations'],'max_calls':24}
                if harness.get('business_mcp'):
                    context.setdefault('capabilities',{})['mcp_business']={'client_path':'/workspace/capability_client.py','operations':harness['business_mcp']['operations'],'max_calls':24}
                if harness.get('knowledge'):
                    context.setdefault('capabilities',{})['knowledge']={'client_path':'/workspace/capability_client.py','operations':['search'],'max_calls':24}
                for kind,binding in harness.get('managed',{}).get('bindings',{}).items():
                    context.setdefault('capabilities',{})[kind]={'client_path':'/workspace/capability_client.py','operations':binding['operations'],'max_calls':24}
            return source, validate_context(context), files

    def products(self, owner):
        with self.store.tx() as con:
            rows = con.execute("SELECT p.id,v.input_mode,v.prompt_mode FROM agent_products p JOIN conversation_versions v ON v.version_id=p.version_id WHERE p.owner=? AND NOT EXISTS(SELECT 1 FROM product_lifecycle l WHERE l.id=p.id) AND NOT EXISTS(SELECT 1 FROM agent_drafts d WHERE d.product_id=p.id AND d.state!='ACTIVE') ORDER BY p.created_at DESC", (owner,)).fetchall()
            from .lifecycle import Lifecycle
            return [Products.product(con, owner, r['id']) | {'protocol': PROTOCOL, 'input_mode': r['input_mode'], 'prompt_mode': r['prompt_mode'],'availability':Lifecycle.availability_view(con,owner,r['id'])} for r in rows]

    def publications(self, owner):
        with self.store.tx() as con:
            return [self.publication(con, owner, row[0]) for row in con.execute('SELECT id FROM conversation_publications WHERE owner=? ORDER BY created_at DESC', (owner,)).fetchall()]

    def listing(self, owner):
        return self.store.query('SELECT c.id,c.publication_id,c.state,c.version,c.created_at,p.name FROM conversations c JOIN conversation_publications r ON r.id=c.publication_id JOIN agent_products p ON p.id=r.product_id WHERE c.owner=? ORDER BY c.created_at DESC LIMIT 100', (owner,))

    def upload_csv(self, owner, ref, payload, key):
        if set(payload) != {'expected_version', 'expected_workspace_revision', 'csv_text'}:
            raise ValueError('Invalid CSV fields')
        if any(type(payload[k]) is not int or payload[k] < 0 for k in ('expected_version', 'expected_workspace_revision')):
            raise ValueError('Invalid expected version')
        value = payload['csv_text']
        if type(value) is not str or not 0 < len(value.encode()) <= 12000 or '\0' in value:
            raise ValueError('CSV must be 1-12000 UTF-8 bytes, no NUL')
        def action(con):
            conversation = AgentDomain.owned(con, 'conversations', ref, owner, live=True)
            self._reconcile(con, conversation)
            conversation = AgentDomain.owned(con, 'conversations', ref, owner, live=True)
            if conversation['version'] != payload['expected_version']:
                raise Conflict('Conversation version changed')
            domain = AgentDomain(TransactionStore(con))
            workspace = domain.get_workspace(owner, conversation['workspace_id'])
            files = workspace['files'] | {'data.csv': base64.b64encode(value.encode()).decode()}
            result = domain.update_workspace(owner, workspace['id'], payload['expected_workspace_revision'], files)
            return {'workspace_id': workspace['id'], 'revision': result['revision'], 'csv_sha256': hashlib.sha256(value.encode()).hexdigest()}
        return Products(self.store).mutation(owner, 'conversation-csv:' + ref, key, payload, 'workspace_write', action)

    def status(self, owner, ref, payload, key):
        if set(payload) != {'expected_revision', 'online'}:
            raise ValueError('Invalid lifecycle fields')
        def action(con):
            return Conversations(TransactionStore(con)).set_online(owner, ref, payload['expected_revision'], payload['online'])
        return Products(self.store).mutation(owner, 'conversation-status:' + ref, key, payload, 'publish', action)
