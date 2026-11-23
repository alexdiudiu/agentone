"""Batch B WP2 capabilities: Memory, Skills, Knowledge and fixed MCP.

PostgreSQL implementation of the legacy product semantics; no SQLite, host
locks, local ledgers, Docker socket or host paths are used.  Version bindings
are frozen JSON in agent_versions.capabilities and validated here.
"""
import hashlib
import json
import re
import secrets
import uuid

from . import mcp as mcp_client

MCP_SERVICE = 'runtime-docs-v1'
MCP_TOOLS = ('runtime_info', 'workspace_rules')
MCP_CATALOG_SHA = hashlib.sha256(json.dumps({
    'server_id': MCP_SERVICE, 'tools': list(MCP_TOOLS)},
    sort_keys=True, separators=(',', ':')).encode()).hexdigest()
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$')
MAX_MEMORY_KEYS = 32
MAX_MEMORY_VALUE = 32768
MAX_SKILL_BINDINGS = 3
MAX_KNOWLEDGE_BINDINGS = 4
MAX_MCP_CALLS_PER_TURN = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS skills (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  revision INT NOT NULL DEFAULT 1,
  content TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(owner_id, name)
);
CREATE TABLE IF NOT EXISTS skill_versions (
  id TEXT PRIMARY KEY,
  skill_id TEXT NOT NULL REFERENCES skills(id),
  seq INT NOT NULL,
  content TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(skill_id, seq)
);
CREATE TABLE IF NOT EXISTS knowledge_documents (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  application_id TEXT,
  end_user_id TEXT,
  title TEXT NOT NULL,
  revision INT NOT NULL DEFAULT 1,
  content TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS knowledge_versions (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
  seq INT NOT NULL,
  content TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(document_id, seq)
);
CREATE TABLE IF NOT EXISTS memory_items (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  application_id TEXT,
  end_user_id TEXT,
  agent_id TEXT NOT NULL,
  session_id TEXT,
  scope TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT NOT NULL DEFAULT '',
  revision INT NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS memory_items_key ON memory_items(
  owner_id, COALESCE(application_id, ''), COALESCE(end_user_id, ''),
  agent_id, COALESCE(session_id, ''), scope, key
);
CREATE INDEX IF NOT EXISTS memory_items_state ON memory_items(owner_id, state);
CREATE TABLE IF NOT EXISTS mcp_services (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  catalog_sha256 TEXT NOT NULL,
  tools JSONB NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE'
);
CREATE TABLE IF NOT EXISTS mcp_calls (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  application_id TEXT,
  end_user_id TEXT,
  agent_id TEXT,
  session_id TEXT,
  turn_id TEXT,
  execution_id TEXT,
  service_id TEXT NOT NULL,
  tool TEXT NOT NULL,
  args_sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING',
  result JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mcp_calls_turn ON mcp_calls(turn_id, created_at);
"""


class CapabilityError(ValueError):
    pass


def _id():
    return str(uuid.uuid4())


def _sha(text):
    return hashlib.sha256((text or '').encode()).hexdigest()


class CapabilityStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-capability-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)
            con.run("""INSERT INTO mcp_services(id,name,catalog_sha256,tools,state)
                       VALUES(:i,:n,:h,(:t)::jsonb,'ACTIVE')
                       ON CONFLICT(id) DO NOTHING""",
                    i=MCP_SERVICE, n='AgentOne runtime docs',
                    h=MCP_CATALOG_SHA, t=json.dumps(list(MCP_TOOLS)))

    # ------------------------------------------------------------- skills
    def create_skill(self, owner, name, content):
        name = str(name or '').strip()
        if name.startswith('__deleted_skill__:'):
            raise CapabilityError('该名称前缀为系统保留')
        if not name or len(name.encode()) > 120:
            raise CapabilityError('skill name required (<=120 bytes)')
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('skill content required')
        if len(content.encode()) > 30000:
            raise CapabilityError('skill content too large')
        with self.ledger._tx() as con:
            sid, vid = _id(), _id()
            con.run("""INSERT INTO skills(id,owner_id,name,content)
                       VALUES(:i,:o,:n,:c)""", i=sid, o=owner, n=name, c=content)
            con.run("""INSERT INTO skill_versions(id,skill_id,seq,content,
                       content_sha256) VALUES(:v,:s,1,:c,:h)""",
                    v=vid, s=sid, c=content, h=_sha(content))
            return {'id': sid, 'version_id': vid, 'name': name, 'seq': 1}

    def list_skills(self, owner):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT id,name,revision,state,updated_at
                              FROM skills WHERE owner_id=:o AND state!='DELETED' ORDER BY name""",
                           o=owner)
            return [{'id': r[0], 'name': r[1], 'revision': r[2],
                     'state': r[3], 'updated_at': r[4]} for r in rows]

    def update_skill(self, owner, skill_id, content, expected_revision):
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('skill content required')
        if len(content.encode()) > 30000:
            raise CapabilityError('skill content too large')
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run("""UPDATE skills SET content=:c,revision=revision+1,
                              updated_at=now()
                              WHERE id=:i AND owner_id=:o AND revision=:r
                                AND state='ACTIVE' RETURNING revision""",
                           c=content, i=skill_id, o=owner,
                           r=int(expected_revision))
            if not rows:
                raise CapabilityError('skill revision conflict or not found')
            return {'id': skill_id, 'revision': rows[0][0]}

    def publish_skill(self, owner, skill_id):
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run("""SELECT content,revision FROM skills
                              WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
                           i=skill_id, o=owner)
            if not rows:
                raise CapabilityError('skill not found')
            content, revision = rows[0]
            last = con.run("""SELECT id,content_sha256 FROM skill_versions
                              WHERE skill_id=:s ORDER BY seq DESC LIMIT 1""",
                           s=skill_id)
            digest = _sha(content)
            if last and last[0][1] == digest:
                return {'id': last[0][0], 'seq': None, 'deduplicated': True}
            seq = con.run("""SELECT COALESCE(MAX(seq),0)+1 FROM skill_versions
                             WHERE skill_id=:s""", s=skill_id)[0][0]
            if int(seq) > 32:
                raise CapabilityError('skill version quota exceeded')
            vid = _id()
            con.run("""INSERT INTO skill_versions(id,skill_id,seq,content,
                       content_sha256) VALUES(:v,:s,:n,:c,:h)""",
                    v=vid, s=skill_id, n=seq, c=content, h=digest)
            return {'id': vid, 'seq': seq, 'skill_revision': revision,
                    'content_sha256': digest}

    def list_skill_versions(self, owner, skill_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.seq,v.content_sha256,v.state,v.created_at
                              FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                              WHERE v.skill_id=:s AND s.owner_id=:o
                              ORDER BY v.seq DESC""", s=skill_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'content_sha256': r[2],
                     'state': r[3], 'created_at': r[4]} for r in rows]

    def skill_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.skill_id,s.name,v.seq,v.content,
                                     v.content_sha256,v.state,s.state
                              FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                              WHERE v.id=:i AND s.owner_id=:o""",
                           i=version_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'skill_id': r[1], 'name': r[2], 'seq': r[3],
                    'content': r[4], 'content_sha256': r[5], 'state': r[6],
                    'binding_state': r[7]}

    # ---------------------------------------------------------- knowledge
    def create_document(self, owner, title, content, application_id=None,
                        end_user_id=None):
        title = str(title or '').strip()
        if not title or len(title.encode()) > 160:
            raise CapabilityError('document title required (<=160 bytes)')
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('document content required')
        if len(content.encode()) > 200000:
            raise CapabilityError('document content too large')
        if end_user_id and not application_id:
            raise CapabilityError('private knowledge requires an application')
        with self.ledger._tx() as con:
            did, vid = _id(), _id()
            con.run("""INSERT INTO knowledge_documents(id,owner_id,application_id,
                       end_user_id,title,content)
                       VALUES(:i,:o,:a,:u,:t,:c)""",
                    i=did, o=owner, a=application_id, u=end_user_id,
                    t=title, c=content)
            con.run("""INSERT INTO knowledge_versions(id,document_id,seq,content,
                       content_sha256) VALUES(:v,:d,1,:c,:h)""",
                    v=vid, d=did, c=content, h=_sha(content))
            return {'id': did, 'version_id': vid, 'title': title, 'seq': 1}

    def list_documents(self, owner):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT id,title,application_id,end_user_id,revision,
                                     state,updated_at FROM knowledge_documents
                              WHERE owner_id=:o AND state!='DELETED' ORDER BY updated_at DESC""",
                           o=owner)
            return [{'id': r[0], 'title': r[1], 'application_id': r[2],
                     'end_user_id': r[3], 'revision': r[4], 'state': r[5],
                     'updated_at': r[6]} for r in rows]

    def update_document(self, owner, document_id, content, expected_revision):
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('document content required')
        if len(content.encode()) > 200000:
            raise CapabilityError('document content too large')
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run("""UPDATE knowledge_documents SET content=:c,
                       revision=revision+1,updated_at=now()
                       WHERE id=:i AND owner_id=:o AND revision=:r
                         AND state='ACTIVE' RETURNING revision""",
                           c=content, i=document_id, o=owner,
                           r=int(expected_revision))
            if not rows:
                raise CapabilityError('document revision conflict or not found')
            seq = con.run("""SELECT COALESCE(MAX(seq),0)+1 FROM knowledge_versions
                             WHERE document_id=:d""", d=document_id)[0][0]
            if int(seq) > 32:
                raise CapabilityError('knowledge version quota exceeded')
            vid = _id()
            con.run("""INSERT INTO knowledge_versions(id,document_id,seq,content,
                       content_sha256) VALUES(:v,:d,:n,:c,:h)""",
                    v=vid, d=document_id, n=seq, c=content, h=_sha(content))
            return {'id': document_id, 'version_id': vid, 'revision': rows[0][0],
                    'seq': seq}

    def delete_document(self, owner, document_id):
        from .lifecycle import LifecycleStore, LifecycleError
        try:
            LifecycleStore(self.ledger).transition(owner, 'knowledge', document_id, 'delete', owner)
        except LifecycleError as exc:
            raise CapabilityError(str(exc)) from exc
        return True

    def list_knowledge_versions(self, owner, document_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.seq,v.content_sha256,v.state,v.created_at
                              FROM knowledge_versions v
                              JOIN knowledge_documents d ON d.id=v.document_id
                              WHERE v.document_id=:d AND d.owner_id=:o
                              ORDER BY v.seq DESC""", d=document_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'content_sha256': r[2],
                     'state': r[3], 'created_at': r[4]} for r in rows]

    def knowledge_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.document_id,d.title,v.seq,v.content,
                                     v.content_sha256,v.state,d.application_id,
                                     d.end_user_id,d.state
                              FROM knowledge_versions v
                              JOIN knowledge_documents d ON d.id=v.document_id
                              WHERE v.id=:i AND d.owner_id=:o""",
                           i=version_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'document_id': r[1], 'title': r[2], 'seq': r[3],
                    'content': r[4], 'content_sha256': r[5], 'state': r[6],
                    'application_id': r[7], 'end_user_id': r[8], 'binding_state': r[9]}

    def search_knowledge(self, owner, version_ids, query, application_id=None,
                         end_user_id=None):
        if not version_ids or not str(query or '').strip():
            return []
        with self.ledger._tx() as con:
            rows = con.run("""SELECT d.id,v.id,d.title,v.seq,v.content,
                                     v.content_sha256,d.application_id,d.end_user_id
                              FROM knowledge_versions v
                              JOIN knowledge_documents d ON d.id=v.document_id
                              WHERE d.owner_id=:o AND v.state='ACTIVE'
                                AND d.state!='DELETED'
                                AND v.id = ANY(:ids)""",
                           o=owner, ids=list(version_ids))
        terms = [term for term in re.split(r'\s+', str(query).casefold())
                 if term]
        if not terms:
            return []
        scored = []
        for row in rows:
            doc_id, vid, title, seq, content, digest, doc_app, doc_user = row
            if application_id:
                if doc_app != application_id:
                    continue
                if doc_user is not None and doc_user != end_user_id:
                    continue
            else:
                if doc_app is not None or doc_user is not None:
                    continue
            for index, paragraph in enumerate((content or '').split('\n\n')):
                low = paragraph.casefold()
                score = sum(low.count(term) for term in terms)
                if score:
                    scored.append((score, row, index, paragraph))
        scored.sort(key=lambda item: (-item[0], item[2]))
        out = []
        for score, row, index, paragraph in scored[:2]:
            doc_id, vid, title, seq, content, digest, _doc_app, _doc_user = row
            excerpt = paragraph.strip()
            if len(excerpt) > 400:
                excerpt = excerpt[:400] + '...'
            out.append({'document_id': doc_id, 'version_id': vid,
                        'title': title, 'version_seq': seq,
                        'paragraph': index, 'excerpt': excerpt,
                        'citation_sha256': _sha(paragraph),
                        'content_sha256': digest, 'score': score})
        return out

    # ------------------------------------------------------------- memory
    @staticmethod
    def _memory_scope(scope_ctx, scope):
        if scope not in ('session', 'long_term'):
            raise CapabilityError('memory scope must be session|long_term')
        if not scope_ctx.get('agent_id'):
            raise CapabilityError('memory requires an agent')
        if scope == 'session' and not scope_ctx.get('session_id'):
            raise CapabilityError('session memory requires a session')
        return scope

    def _memory_key(self, con, scope_ctx, scope, key):
        scope = self._memory_scope(scope_ctx, scope)
        if not KEY_RE.match(str(key or '')):
            raise CapabilityError('invalid memory key')
        session_id = scope_ctx.get('session_id') if scope == 'session' else None
        rows = con.run("""SELECT id,value,revision,state FROM memory_items
                          WHERE owner_id=:o
                            AND COALESCE(application_id,'')=COALESCE(:a,'')
                            AND COALESCE(end_user_id,'')=COALESCE(:u,'')
                            AND agent_id=:g
                            AND COALESCE(session_id,'')=COALESCE(:s,'')
                            AND scope=:sc AND key=:k""",
                       o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                       u=scope_ctx.get('end_user_id'),
                       g=scope_ctx['agent_id'], s=session_id, sc=scope, k=key)
        return rows[0] if rows else None, session_id

    def memory_get(self, scope_ctx, scope, key):
        with self.ledger._tx() as con:
            row, _ = self._memory_key(con, scope_ctx, scope, key)
            if not row or row[3] != 'ACTIVE':
                return None
            return {'key': key, 'value': row[1], 'revision': row[2],
                    'scope': scope}

    def memory_list(self, scope_ctx, scope):
        scope = self._memory_scope(scope_ctx, scope)
        session_id = scope_ctx.get('session_id') if scope == 'session' else None
        with self.ledger._tx() as con:
            rows = con.run("""SELECT key,revision,updated_at FROM memory_items
                              WHERE owner_id=:o
                                AND COALESCE(application_id,'')=COALESCE(:a,'')
                                AND COALESCE(end_user_id,'')=COALESCE(:u,'')
                                AND agent_id=:g
                                AND COALESCE(session_id,'')=COALESCE(:s,'')
                                AND scope=:sc AND state='ACTIVE'
                              ORDER BY key""",
                           o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                           u=scope_ctx.get('end_user_id'),
                           g=scope_ctx['agent_id'], s=session_id, sc=scope)
            return [{'key': r[0], 'revision': r[1], 'updated_at': r[2]}
                    for r in rows]

    def memory_put(self, scope_ctx, scope, key, value, expected_revision=None,
                   provenance=None):
        scope = self._memory_scope(scope_ctx, scope)
        if not isinstance(value, str) or len(value.encode()) > MAX_MEMORY_VALUE:
            raise CapabilityError('memory value too large')
        with self.ledger._tx() as con:
            row, session_id = self._memory_key(con, scope_ctx, scope, key)
            if row is None:
                count = con.run("""SELECT count(*) FROM memory_items
                                   WHERE owner_id=:o AND agent_id=:g
                                     AND scope=:sc AND state='ACTIVE'""",
                                o=scope_ctx['owner_id'],
                                g=scope_ctx['agent_id'], sc=scope)[0][0]
                if int(count) >= MAX_MEMORY_KEYS:
                    raise CapabilityError('memory key quota exceeded')
                item_id = _id()
                con.run("""INSERT INTO memory_items(id,owner_id,application_id,
                           end_user_id,agent_id,session_id,scope,key,value,
                           revision,state,provenance)
                           VALUES(:i,:o,:a,:u,:g,:s,:sc,:k,:v,1,'ACTIVE',
                                  (:p)::jsonb)""",
                        i=item_id, o=scope_ctx['owner_id'],
                        a=scope_ctx.get('application_id'),
                        u=scope_ctx.get('end_user_id'), g=scope_ctx['agent_id'],
                        s=session_id, sc=scope, k=key, v=value,
                        p=json.dumps(provenance or {}))
                return {'key': key, 'revision': 1, 'scope': scope}
            if expected_revision is None:
                raise CapabilityError('expected_revision required for update')
            if int(expected_revision) != int(row[2]):
                raise CapabilityError('memory revision conflict')
            con.run("""UPDATE memory_items SET value=:v,revision=revision+1,
                       state='ACTIVE',provenance=(:p)::jsonb,updated_at=now()
                       WHERE id=:i""",
                    v=value, p=json.dumps(provenance or {}), i=row[0])
            return {'key': key, 'revision': int(row[2]) + 1, 'scope': scope}

    def memory_delete(self, scope_ctx, scope, key, expected_revision=None):
        with self.ledger._tx() as con:
            row, _ = self._memory_key(con, scope_ctx, scope, key)
            if not row or row[3] != 'ACTIVE':
                return False
            if expected_revision is not None and int(expected_revision) != int(row[2]):
                raise CapabilityError('memory revision conflict')
            con.run("""UPDATE memory_items SET state='DELETED',value='',
                       revision=revision+1,updated_at=now() WHERE id=:i""",
                    i=row[0])
            return True

    # --------------------------------------------------------------- mcp
    def mcp_service(self):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT id,name,catalog_sha256,tools,state
                              FROM mcp_services WHERE id=:i""", i=MCP_SERVICE)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'name': r[1], 'catalog_sha256': r[2],
                    'tools': r[3], 'state': r[4]}

    def mcp_call(self, scope_ctx, tool, arguments):
        if tool not in MCP_TOOLS:
            raise CapabilityError('MCP tool not allowed')
        if not isinstance(arguments, dict):
            raise CapabilityError('MCP arguments must be an object')
        raw_args = json.dumps(arguments, sort_keys=True, separators=(',', ':'))
        args_sha = _sha(raw_args)
        call_id = _id()
        with self.ledger._tx() as con:
            count = con.run("""SELECT count(*) FROM mcp_calls
                               WHERE turn_id=:t""",
                            t=scope_ctx.get('turn_id'))[0][0]
            if int(count) >= MAX_MCP_CALLS_PER_TURN:
                raise CapabilityError('MCP call quota exceeded')
            con.run("""INSERT INTO mcp_calls(id,owner_id,application_id,end_user_id,
                       agent_id,session_id,turn_id,execution_id,service_id,tool,
                       args_sha256,state)
                       VALUES(:i,:o,:a,:u,:g,:s,:t,:e,:sv,:tool,:h,'PENDING')""",
                    i=call_id, o=scope_ctx['owner_id'],
                    a=scope_ctx.get('application_id'),
                    u=scope_ctx.get('end_user_id'), g=scope_ctx.get('agent_id'),
                    s=scope_ctx.get('session_id'), t=scope_ctx.get('turn_id'),
                    e=scope_ctx.get('execution_id'), sv=MCP_SERVICE,
                    tool=tool, h=args_sha)
        try:
            value = mcp_client.call(tool, arguments)
        except Exception as exc:
            with self.ledger._tx() as con:
                con.run("""UPDATE mcp_calls SET state='FAILED',error=:e,
                           updated_at=now() WHERE id=:i""",
                        e=str(exc)[:500], i=call_id)
            raise CapabilityError('MCP call failed: %s' % str(exc)[:200]) from None
        with self.ledger._tx() as con:
            con.run("""UPDATE mcp_calls SET state='SUCCEEDED',
                       result=(:r)::jsonb,updated_at=now() WHERE id=:i""",
                    r=json.dumps(value), i=call_id)
        return {'tool': tool, 'result': value, 'call_id': call_id}

    # --------------------------------------------------------- bindings
    def normalize(self, owner, raw):
        raw = raw if isinstance(raw, dict) else {}
        memory = raw.get('memory') or {}
        if not isinstance(memory, dict):
            raise CapabilityError('memory binding must be an object')
        memory = {'session': bool(memory.get('session')),
                  'long_term': bool(memory.get('long_term'))}
        skills = []
        for vid in raw.get('skill_version_ids') or []:
            version = self.skill_version(owner, str(vid))
            if not version or (version['state'] != 'ACTIVE' or version['binding_state'] != 'ACTIVE'):
                raise CapabilityError('skill version not found or revoked')
            if version['id'] not in skills:
                skills.append(version['id'])
        if len(skills) > MAX_SKILL_BINDINGS:
            raise CapabilityError('too many skill bindings')
        knowledge = []
        for vid in raw.get('knowledge_version_ids') or []:
            version = self.knowledge_version(owner, str(vid))
            if not version or (version['state'] != 'ACTIVE' or version['binding_state'] != 'ACTIVE'):
                raise CapabilityError('knowledge version not found or deleted')
            if version['id'] not in knowledge:
                knowledge.append(version['id'])
        if len(knowledge) > MAX_KNOWLEDGE_BINDINGS:
            raise CapabilityError('too many knowledge bindings')
        mcp_raw = raw.get('mcp') or {}
        mcp = {}
        if mcp_raw:
            if not isinstance(mcp_raw, dict) or mcp_raw.get('service') not in (
                    None, MCP_SERVICE):
                raise CapabilityError('MCP service not allowed')
            tools = []
            for tool in mcp_raw.get('tools') or []:
                if tool not in MCP_TOOLS:
                    raise CapabilityError('MCP tool not allowed')
                if tool not in tools:
                    tools.append(tool)
            mcp = {'service': MCP_SERVICE, 'tools': tools,
                   'catalog_sha256': MCP_CATALOG_SHA}
        tools_raw = raw.get('tools') or {}
        if not isinstance(tools_raw, dict):
            raise CapabilityError('tool binding must be an object')
        return {'memory': memory, 'skill_version_ids': skills,
                'knowledge_version_ids': knowledge, 'mcp': mcp,
                'tools': {'code': bool(tools_raw.get('code')),
                          'browser': bool(tools_raw.get('browser'))}}

    def runtime_context(self, owner, capabilities):
        caps = capabilities if isinstance(capabilities, dict) else {}
        skills = []
        for vid in caps.get('skill_version_ids') or []:
            version = self.skill_version(owner, vid)
            if version and version['state'] == 'ACTIVE':
                skills.append({'id': version['id'], 'name': version['name'],
                               'content': version['content'],
                               'content_sha256': version['content_sha256']})
        return {
            'memory': caps.get('memory') or {'session': False,
                                             'long_term': False},
            'skills': skills,
            'knowledge_version_ids': list(caps.get('knowledge_version_ids') or []),
            'mcp': caps.get('mcp') or {},
            'tools': caps.get('tools') or {'code': False, 'browser': False},
        }
