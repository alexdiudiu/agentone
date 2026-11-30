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

from . import config, mcp as mcp_client, memory_index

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
_KEEP_EMBEDDING = object()
MAX_MCP_CALLS_PER_TURN = 8
LOOP_LIMITS = {
    'max_steps': (6, 12),
    'max_model_calls': (6, 24),
    'max_tool_calls': (12, 64),
}


def normalize_loop(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise CapabilityError('loop binding must be an object')
    limits = {}
    for name, (default, maximum) in LOOP_LIMITS.items():
        value = raw.get(name, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise CapabilityError('loop.%s must be an integer between 1 and %d' % (name, maximum))
        limits[name] = value
    if 'timeout_seconds' in raw:
        value = raw['timeout_seconds']
        if type(value) is not int or not 30 <= value <= 7200:
            raise CapabilityError('loop.timeout_seconds must be an integer between 30 and 7200')
        limits['timeout_seconds'] = value
    return limits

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
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS embedding_connection_id TEXT;
CREATE TABLE IF NOT EXISTS knowledge_ingestions (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL UNIQUE,
  owner_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING',
  stage TEXT,
  attempts INT NOT NULL DEFAULT 0,
  error TEXT,
  chunk_count INT,
  embedding_model TEXT,
  embedding_dim INT,
  collection TEXT,
  truncated BOOLEAN NOT NULL DEFAULT FALSE,
  omitted_chunks INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL,
  seq INT NOT NULL,
  text TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  start_offset INT NOT NULL,
  end_offset INT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(version_id, seq)
);
CREATE INDEX IF NOT EXISTS knowledge_chunks_version
  ON knowledge_chunks(version_id, seq);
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
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS memory_instance_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS memory_items_instance_key ON memory_items(
  owner_id, COALESCE(application_id, ''), COALESCE(end_user_id, ''),
  COALESCE(memory_instance_id, ''), (CASE WHEN memory_instance_id IS NULL THEN agent_id ELSE '' END),
  COALESCE(session_id, ''), scope, key
);
DROP INDEX IF EXISTS memory_items_key;
CREATE INDEX IF NOT EXISTS memory_items_state ON memory_items(owner_id, state);
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS index_state TEXT NOT NULL DEFAULT 'PENDING';
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS content_sha256 TEXT;
CREATE TABLE IF NOT EXISTS memory_facts (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  application_id TEXT,
  end_user_id TEXT,
  agent_id TEXT NOT NULL,
  session_id TEXT,
  scope TEXT NOT NULL,
  text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'CANDIDATE',
  confidence NUMERIC(4,3),
  source_turn_id TEXT,
  extractor TEXT NOT NULL,
  engine_id TEXT,
  content_sha256 TEXT NOT NULL,
  superseded_by TEXT,
  expires_at TIMESTAMPTZ,
  last_used_at TIMESTAMPTZ,
  index_state TEXT NOT NULL DEFAULT 'PENDING',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS memory_instance_id TEXT;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS revision INT NOT NULL DEFAULT 1;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS supersedes TEXT;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS deletion_requested_at TIMESTAMPTZ;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS truncated BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS omitted_chunks INT;
CREATE INDEX IF NOT EXISTS memory_facts_sha
  ON memory_facts(owner_id, agent_id, COALESCE(session_id,''), content_sha256);
CREATE TABLE IF NOT EXISTS memory_fact_changes (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  fact_id TEXT NOT NULL,
  action TEXT NOT NULL,
  text TEXT,
  state TEXT NOT NULL DEFAULT 'PENDING',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at TIMESTAMPTZ,
  decided_by TEXT
);
CREATE INDEX IF NOT EXISTS memory_facts_scope
  ON memory_facts(owner_id, agent_id, state, scope);
CREATE INDEX IF NOT EXISTS memory_facts_expiry
  ON memory_facts(expires_at) WHERE state='ACTIVE';
CREATE TABLE IF NOT EXISTS memory_events (
  id BIGSERIAL PRIMARY KEY,
  owner_id TEXT NOT NULL,
  fact_id TEXT,
  item_id TEXT,
  action TEXT NOT NULL,
  actor TEXT,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS memory_events_owner
  ON memory_events(owner_id, created_at DESC);
CREATE TABLE IF NOT EXISTS memory_generations (
  collection TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'SHADOW',
  embedding_source TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  activated_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS memory_generations_active
  ON memory_generations(state) WHERE state='ACTIVE';
ALTER TABLE memory_generations ADD COLUMN IF NOT EXISTS coverage_at TIMESTAMPTZ;
ALTER TABLE memory_generations ADD COLUMN IF NOT EXISTS coverage_expected INT;
ALTER TABLE memory_generations ADD COLUMN IF NOT EXISTS coverage_found INT;
ALTER TABLE memory_generations ADD COLUMN IF NOT EXISTS coverage_sha TEXT;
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


def budget_memory_facts(facts, max_chars=2000):
    """Preserve provenance while bounding combined session/long-term text."""
    selected = []
    remaining = max(0, int(max_chars))
    for fact in facts:
        text = str(fact.get('text') or '')
        if not text:
            continue
        if len(text) > remaining:
            continue
        selected.append(dict(fact))
        remaining -= len(text)
    return selected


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
            from . import memory_index
            con.run("""INSERT INTO memory_generations(
                           collection,state,embedding_source,activated_at)
                       SELECT :c,'ACTIVE',:s,now()
                        WHERE NOT EXISTS (
                            SELECT 1 FROM memory_generations WHERE state='ACTIVE')
                       ON CONFLICT (collection) DO NOTHING""",
                    c=config.MEMORY_COLLECTION,
                    s=memory_index.embedding_source())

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
    def _enqueue_knowledge_ingest(self, owner, version_id, force=False):
        payload = {'kind': 'knowledge_ingest', 'action': 'upsert',
                   'owner_id': owner, 'version_id': version_id}
        key = 'kb-ingest:%s' % version_id
        if force:
            key += ':attempt:' + _id()
        try:
            return self.ledger.enqueue('knowledge_ingest', payload,
                                       tenant=owner, idempotency_key=key)
        except Exception:
            # Ingestion is repairable; the source text is already in PG.
            return None

    @staticmethod
    def _check_knowledge_embedding(con, owner, connection_id):
        if connection_id is None:
            return
        if not isinstance(connection_id, str) or not con.run(
                """SELECT id FROM model_connections WHERE id=:i AND owner_id=:o
                    AND model_kind='embedding' AND state='ACTIVE' FOR SHARE""",
                i=connection_id, o=owner):
            raise CapabilityError('active Embedding connection required')

    def create_document(self, owner, title, content, application_id=None,
                        end_user_id=None, embedding_connection_id=None):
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
            if embedding_connection_id is not None:
                from .lifecycle import lock_owner
                lock_owner(con, owner)
                self._check_knowledge_embedding(con, owner, embedding_connection_id)
            did, vid = _id(), _id()
            con.run("""INSERT INTO knowledge_documents(id,owner_id,application_id,
                       end_user_id,title,content)
                       VALUES(:i,:o,:a,:u,:t,:c)""",
                    i=did, o=owner, a=application_id, u=end_user_id,
                    t=title, c=content)
            con.run("""INSERT INTO knowledge_versions(id,document_id,seq,content,
                       content_sha256,embedding_connection_id) VALUES(:v,:d,1,:c,:h,:e)""",
                    v=vid, d=did, c=content, h=_sha(content), e=embedding_connection_id)
            result = {'id': did, 'version_id': vid, 'title': title, 'seq': 1}
        self._enqueue_knowledge_ingest(owner, version_id=vid)
        return result

    def list_documents(self, owner):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT id,title,application_id,end_user_id,revision,
                                     state,updated_at FROM knowledge_documents
                              WHERE owner_id=:o AND state!='DELETED' ORDER BY updated_at DESC""",
                           o=owner)
            return [{'id': r[0], 'title': r[1], 'application_id': r[2],
                     'end_user_id': r[3], 'revision': r[4], 'state': r[5],
                     'updated_at': r[6]} for r in rows]

    def update_document(self, owner, document_id, content, expected_revision,
                        embedding_connection_id=_KEEP_EMBEDDING):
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
            if embedding_connection_id is _KEEP_EMBEDDING:
                previous = con.run(
                    """SELECT embedding_connection_id FROM knowledge_versions
                        WHERE document_id=:d ORDER BY seq DESC LIMIT 1""", d=document_id)
                embedding_connection_id = previous[0][0] if previous else None
            self._check_knowledge_embedding(con, owner, embedding_connection_id)
            if int(seq) > 32:
                raise CapabilityError('knowledge version quota exceeded')
            vid = _id()
            con.run("""INSERT INTO knowledge_versions(id,document_id,seq,content,
                       content_sha256,embedding_connection_id) VALUES(:v,:d,:n,:c,:h,:e)""",
                    v=vid, d=document_id, n=seq, c=content, h=_sha(content), e=embedding_connection_id)
            result = {'id': document_id, 'version_id': vid,
                      'revision': rows[0][0], 'seq': seq}
        self._enqueue_knowledge_ingest(owner, version_id=vid)
        return result

    def delete_document(self, owner, document_id):
        from .lifecycle import LifecycleStore, LifecycleError
        try:
            LifecycleStore(self.ledger).transition(owner, 'knowledge', document_id, 'delete', owner)
        except LifecycleError as exc:
            raise CapabilityError(str(exc)) from exc
        return True

    def list_knowledge_versions(self, owner, document_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.seq,v.content_sha256,v.state,v.created_at,v.embedding_connection_id
                              FROM knowledge_versions v
                              JOIN knowledge_documents d ON d.id=v.document_id
                              WHERE v.document_id=:d AND d.owner_id=:o
                              ORDER BY v.seq DESC""", d=document_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'content_sha256': r[2],
                     'state': r[3], 'created_at': r[4], 'embedding_connection_id': r[5]} for r in rows]

    def knowledge_status(self, owner, document_id):
        from . import knowledge_index
        return knowledge_index.status(self.ledger, owner,
                                      document_id=document_id)

    def reingest_document(self, owner, document_id):
        with self.ledger._tx() as con:
            versions = [r[0] for r in con.run(
                """SELECT v.id FROM knowledge_versions v
                    JOIN knowledge_documents d ON d.id=v.document_id
                   WHERE v.document_id=:d AND d.owner_id=:o
                     AND v.state='ACTIVE' AND d.state='ACTIVE'""",
                d=document_id, o=owner)]
        jobs = []
        for version_id in versions:
            job_id = self._enqueue_knowledge_ingest(
                owner, version_id=version_id, force=True)
            if job_id:
                jobs.append({'version_id': version_id, 'job_id': job_id})
        return {'queued': len(jobs), 'jobs': jobs}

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

    def _knowledge_lexical(self, owner, version_ids, query,
                           application_id=None, end_user_id=None):
        if not version_ids:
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

    def search_knowledge(self, owner, version_ids, query, application_id=None,
                         end_user_id=None):
        if not version_ids or not str(query or '').strip():
            return []
        from . import knowledge_index
        ready = knowledge_index.ready_versions(self.ledger, owner, version_ids)
        vector_hits = None
        if ready:
            vector_hits = knowledge_index.search(
                self.ledger, owner, ready, query,
                application_id=application_id, end_user_id=end_user_id)
        if vector_hits is None or not ready or not vector_hits:
            # No usable vector result: every bound version stays lexical.
            return self._knowledge_lexical(
                owner, version_ids, query, application_id, end_user_id)
        rest = [v for v in version_ids if v not in ready]
        lexical = self._knowledge_lexical(
            owner, rest, query, application_id, end_user_id) if rest else []
        merged = list(vector_hits)
        seen = {(hit['version_id'], hit['paragraph']) for hit in merged}
        for hit in lexical:
            key = (hit['version_id'], hit['paragraph'])
            if key not in seen:
                merged.append(hit)
                seen.add(key)
        return merged[:5]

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

    def _memory_key(self, con, scope_ctx, scope, key, for_update=False):
        scope = self._memory_scope(scope_ctx, scope)
        if not KEY_RE.match(str(key or '')):
            raise CapabilityError('invalid memory key')
        session_id = scope_ctx.get('session_id') if scope == 'session' else None
        rows = con.run("""SELECT id,value,revision,state FROM memory_items
                          WHERE owner_id=:o
                            AND COALESCE(application_id,'')=COALESCE(:a,'')
                            AND COALESCE(end_user_id,'')=COALESCE(:u,'')
                            AND (CAST(:m AS TEXT) IS NOT NULL OR agent_id=:g)
                            AND memory_instance_id IS NOT DISTINCT FROM CAST(:m AS TEXT)
                            AND COALESCE(session_id,'')=COALESCE(:s,'')
                            AND scope=:sc AND key=:k""" +
                       (" FOR UPDATE" if for_update else ""),
                       o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                       u=scope_ctx.get('end_user_id'),
                       g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'), s=session_id, sc=scope, k=key)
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
                                AND (CAST(:m AS TEXT) IS NOT NULL OR agent_id=:g)
                            AND memory_instance_id IS NOT DISTINCT FROM CAST(:m AS TEXT)
                                AND COALESCE(session_id,'')=COALESCE(:s,'')
                                AND scope=:sc AND state='ACTIVE'
                              ORDER BY key""",
                           o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                           u=scope_ctx.get('end_user_id'),
                           g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'), s=session_id, sc=scope)
            return [{'key': r[0], 'revision': r[1], 'updated_at': r[2]}
                    for r in rows]

    def _enqueue_memory_index(self, con, owner, target, target_id, action, revision):
        """Commit index work atomically with the authoritative Memory change."""
        self.ledger.enqueue(
            'memory_index',
            {'kind': 'memory_index', 'target': target, 'id': target_id,
             'action': action, 'owner_id': owner, 'revision': int(revision)},
            tenant=owner,
            idempotency_key='mem-index:%s:%s:%s:%s'
                            % (target, target_id, revision, action),
            connection=con)

    def memory_put(self, scope_ctx, scope, key, value, expected_revision=None,
                   provenance=None):
        scope = self._memory_scope(scope_ctx, scope)
        if not isinstance(value, str) or len(value.encode()) > MAX_MEMORY_VALUE:
            raise CapabilityError('memory value too large')
        digest = _sha(key + '\x00' + value)
        with self.ledger._tx() as con:
            memory_index.lock_memory_write(con)
            row, session_id = self._memory_key(con, scope_ctx, scope, key, for_update=True)
            if row is None:
                count = con.run("""SELECT count(*) FROM memory_items
                                   WHERE owner_id=:o AND (CAST(:m AS TEXT) IS NOT NULL OR agent_id=:g)
                            AND memory_instance_id IS NOT DISTINCT FROM CAST(:m AS TEXT)
                                     AND scope=:sc AND state='ACTIVE'""",
                                o=scope_ctx['owner_id'],
                                g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'), sc=scope)[0][0]
                if int(count) >= MAX_MEMORY_KEYS:
                    raise CapabilityError('memory key quota exceeded')
                item_id = _id()
                con.run("""INSERT INTO memory_items(id,owner_id,application_id,
                           end_user_id,agent_id,session_id,scope,key,value,memory_instance_id,
                           revision,state,provenance,content_sha256,index_state)
                           VALUES(:i,:o,:a,:u,:g,:s,:sc,:k,:v,:m,1,'ACTIVE',
                                  (:p)::jsonb,:h,'PENDING')""",
                        i=item_id, o=scope_ctx['owner_id'],
                        a=scope_ctx.get('application_id'),
                        u=scope_ctx.get('end_user_id'), g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'),
                        s=session_id, sc=scope, k=key, v=value,
                        p=json.dumps(provenance or {}), h=digest)
                result = {'id': item_id, 'key': key, 'revision': 1,
                          'scope': scope}
            else:
                if expected_revision is None:
                    raise CapabilityError('expected_revision required for update')
                if int(expected_revision) != int(row[2]):
                    raise CapabilityError('memory revision conflict')
                con.run("""UPDATE memory_items SET value=:v,revision=revision+1,
                           state='ACTIVE',provenance=(:p)::jsonb,
                           content_sha256=:h,index_state='PENDING',updated_at=now()
                           WHERE id=:i""",
                        v=value, p=json.dumps(provenance or {}), h=digest,
                        i=row[0])
                result = {'id': row[0], 'key': key,
                          'revision': int(row[2]) + 1, 'scope': scope}
            self._enqueue_memory_index(con, scope_ctx['owner_id'], 'item', result['id'],
                                       'upsert', result['revision'])
        return result

    def memory_delete(self, scope_ctx, scope, key, expected_revision=None):
        item_id = None
        revision = 0
        with self.ledger._tx() as con:
            memory_index.lock_memory_write(con)
            row, _ = self._memory_key(con, scope_ctx, scope, key, for_update=True)
            if not row or row[3] != 'ACTIVE':
                return False
            if expected_revision is not None and int(expected_revision) != int(row[2]):
                raise CapabilityError('memory revision conflict')
            item_id, revision = row[0], int(row[2]) + 1
            con.run("""UPDATE memory_items SET state='DELETED',value='',
                       revision=revision+1,index_state='PENDING',updated_at=now()
                       WHERE id=:i""",
                    i=item_id)
            self._enqueue_memory_index(con, scope_ctx['owner_id'], 'item', item_id,
                                       'delete', revision)
        return True

    def memory_delete_by_id(self, owner, item_id, expected_revision=None):
        """Management delete by stable id, so the full scope is implicit."""
        with self.ledger._tx() as con:
            memory_index.lock_memory_write(con)
            rows = con.run(
                """SELECT owner_id,application_id,end_user_id,agent_id,
                          session_id,scope,key,revision
                     FROM memory_items
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' FOR UPDATE""",
                i=item_id, o=owner)
            if not rows:
                return False
            revision = int(rows[0][7])
            if expected_revision is not None and int(expected_revision) != revision:
                raise CapabilityError('memory revision conflict')
            con.run("""UPDATE memory_items SET state='DELETED', value='',
                       revision=revision+1, index_state='PENDING', updated_at=now()
                       WHERE id=:i AND owner_id=:o""", i=item_id, o=owner)
            self._enqueue_memory_index(con, owner, 'item', item_id, 'delete',
                                       revision=revision + 1)
        return True

    def memory_context(self, scope_ctx, limit=6, query=None):
        from .memory_retrieval import retrieve
        self._memory_scope(scope_ctx, "session" if scope_ctx.get("session_id") else "long_term")
        return retrieve(self.ledger, scope_ctx, query, limit=limit)

    def memory_facts_context(self, scope_ctx, limit=6, query=None):
        """Feed accepted facts into the runtime; always re-read PG state."""
        owner = scope_ctx['owner_id']
        agent_id = scope_ctx['agent_id']
        session_id = scope_ctx.get('session_id')
        instance_id = scope_ctx.get("memory_instance_id")
        clauses = ["owner_id=:o", "state='ACTIVE'",
                   "(expires_at IS NULL OR expires_at>now())"]
        params = {"o": owner, "n": min(int(limit), 20)}
        if instance_id:
            clauses.append("memory_instance_id=:m")
            params["m"] = instance_id
        else:
            clauses.extend(("memory_instance_id IS NULL", "agent_id=:g"))
            params["g"] = agent_id
        for field in ("application_id", "end_user_id"):
            value = scope_ctx.get(field)
            if value is None:
                clauses.append("%s IS NULL" % field)
            else:
                clauses.append("%s=:%s" % (field, field))
                params[field] = value
        clauses.append("session_id=:s" if session_id else "session_id IS NULL")
        if session_id:
            params["s"] = session_id
        if query:
            try:
                from . import ai, memory_index
                vector = ai.embed([str(query)])[0]
                must = [
                    {"key": "kind", "match": {"value": "fact"}},
                    {"key": "owner_id", "match": {"value": owner}},
                    {"key": "memory_instance_id" if instance_id else "agent_id",
                     "match": {"value": instance_id or agent_id}},
                    {"key": "state", "match": {"value": "ACTIVE"}},
                ]
                if session_id:
                    must.append({"key": "session_id",
                                 "match": {"value": session_id}})
                must.append({"key": "scope", "match": {
                    "value": "session" if session_id else "long_term"}})
                for field in ("application_id", "end_user_id"):
                    if scope_ctx.get(field) is not None:
                        must.append({"key": field, "match": {"value": scope_ctx[field]}})
                hits = ai.search(vector, query_filter={"must": must},
                                 limit=max(int(limit) * 2, 10),
                                 name=memory_index.active_collection(self.ledger))
                points = hits.get("result") or []
                ids = [rid for p in points if (rid := memory_index.hit_record_id(p))]
                if ids:
                    with self.ledger._tx() as con:
                        rows = con.run(
                            """SELECT id,text,scope,confidence,source_turn_id,
                                      revision FROM memory_facts
                                WHERE id = ANY(:ids) AND """ +
                            " AND ".join(clauses), ids=ids, **params)
                    by_id = {row[0]: row for row in rows}
                    matches = []
                    for point in points:
                        rid = memory_index.hit_record_id(point)
                        row = by_id.get(rid)
                        if row and memory_index.hit_matches_revision(point, row[5]):
                            matches.append(row)
                            del by_id[rid]
                    if matches:
                        return [{"id": r[0], "text": r[1], "scope": r[2],
                                 "confidence": r[3], "source_turn_id": r[4],
                                 "revision": r[5]} for r in matches[:int(limit)]]
            except Exception:
                # Semantic retrieval is best-effort; recent facts still apply.
                pass
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,text,scope,confidence,source_turn_id,revision
                     FROM memory_facts WHERE """ + " AND ".join(clauses) +
                " ORDER BY updated_at DESC LIMIT :n", **params)
            return [{"id": r[0], "text": r[1], "scope": r[2],
                     "confidence": r[3], "source_turn_id": r[4],
                     "revision": r[5]} for r in rows]

    def memory_list_owner(self, owner, agent_id=None, scope=None,
                          application_id=None, end_user_id=None,
                          session_id=None, limit=200):
        """Management view: metadata only, values are revealed separately."""
        clauses = ["owner_id=:o", "state='ACTIVE'"]
        params = {'o': owner, 'n': min(int(limit), 500)}
        for name, value in (
                ('agent_id', agent_id), ('scope', scope),
                ('application_id', application_id),
                ('end_user_id', end_user_id), ('session_id', session_id)):
            if value is not None:
                clauses.append('%s=:%s' % (name, name))
                params[name] = value
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,application_id,end_user_id,session_id,
                          scope,key,revision,index_state,updated_at
                     FROM memory_items WHERE """ + " AND ".join(clauses) +
                " ORDER BY updated_at DESC LIMIT :n", **params)
            return [{'id': r[0], 'agent_id': r[1], 'application_id': r[2],
                     'end_user_id': r[3], 'session_id': r[4], 'scope': r[5],
                     'key': r[6], 'revision': r[7], 'index_state': r[8],
                     'updated_at': r[9]} for r in rows]

    def memory_item_reveal(self, owner, item_id, actor='owner'):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT key,value,scope,revision FROM memory_items
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
                i=item_id, o=owner)
            if not rows:
                return None
            con.run("""INSERT INTO memory_events(owner_id,item_id,action,actor,detail)
                       VALUES(:o,:i,'reveal',:a,'{}'::jsonb)""",
                    o=owner, i=item_id, a=actor)
            return {'id': item_id, 'key': rows[0][0], 'value': rows[0][1],
                    'scope': rows[0][2], 'revision': rows[0][3]}

    def memory_fact_reveal(self, owner, fact_id, actor='owner'):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT text,scope,state FROM memory_facts
                    WHERE id=:i AND owner_id=:o
                      AND state IN ('ACTIVE','CANDIDATE')""",
                i=fact_id, o=owner)
            if not rows:
                return None
            con.run("""INSERT INTO memory_events(owner_id,fact_id,action,actor,detail)
                       VALUES(:o,:f,'reveal',:a,'{}'::jsonb)""",
                    o=owner, f=fact_id, a=actor)
            return {'id': fact_id, 'text': rows[0][0], 'scope': rows[0][1],
                    'state': rows[0][2]}

    # ------------------------------------------------------- extracted facts
    def memory_fact_list(self, owner, state='ACTIVE', agent_id=None,
                         application_id=None, end_user_id=None, session_id=None,
                         scope=None, limit=100, memory_instance_id=None):
        clauses = ["owner_id=:o", "state=:s"]
        params = {'o': owner, 's': state, 'n': min(int(limit), 200)}
        for name, value in (
                ('agent_id', agent_id), ('application_id', application_id),
                ('end_user_id', end_user_id), ('session_id', session_id),
                ('scope', scope), ('memory_instance_id', memory_instance_id)):
            if value is not None:
                clauses.append('%s=:%s' % (name, name))
                params[name] = value
        sql = ("""SELECT id,agent_id,application_id,end_user_id,session_id,scope,
                         text,state,confidence,source_turn_id,extractor,
                         superseded_by,expires_at,created_at,updated_at,memory_instance_id,supersedes
                    FROM memory_facts WHERE """ + " AND ".join(clauses) +
               " ORDER BY created_at DESC LIMIT :n")
        with self.ledger._tx() as con:
            rows = con.run(sql, **params)
            items = [{'id': r[0], 'agent_id': r[1], 'application_id': r[2],
                      'end_user_id': r[3], 'session_id': r[4], 'scope': r[5],
                      'text': r[6], 'state': r[7], 'confidence': r[8],
                      'source_turn_id': r[9], 'extractor': r[10],
                      'superseded_by': r[11], 'expires_at': r[12],
                      'created_at': r[13], 'updated_at': r[14], 'memory_instance_id': r[15],
                      'supersedes': r[16]}
                     for r in rows]
            if state == 'CANDIDATE':
                self._mark_near_duplicates(con, owner, items)
            return items

    @staticmethod
    def _same_fact_scope(item, active):
        """Exact scope match; NULL is a value, never a wildcard."""
        for field, index in (('application_id', 3), ('end_user_id', 4),
                             ('session_id', 5), ('scope', 6),
                             ('memory_instance_id', 7)):
            if item.get(field) != active[index]:
                return False
        if item.get('memory_instance_id') is None:
            return item.get('agent_id') == active[2]
        return True

    def _mark_near_duplicates(self, con, owner, items):
        """Surface near-duplicates for review; never merge or auto-resolve."""
        from .memory_retrieval import NEAR_DUPLICATE_THRESHOLD, jaccard
        active = con.run(
            """SELECT id,text,agent_id,application_id,end_user_id,session_id,
                      scope,memory_instance_id FROM memory_facts
                WHERE owner_id=:o AND state='ACTIVE'
                ORDER BY updated_at DESC LIMIT 500""", o=owner)
        for item in items:
            best = None
            for row in active:
                if row[0] == item['id'] or row[0] == item.get('supersedes'):
                    continue
                if not self._same_fact_scope(item, row):
                    continue
                score = jaccard(item.get('text'), row[1])
                if score >= NEAR_DUPLICATE_THRESHOLD and (best is None or score > best[1]):
                    best = (row[0], score)
            if best:
                item['near_duplicate_of'] = best[0]
                item['near_duplicate_score'] = round(best[1], 3)

    def memory_fact_get(self, owner, fact_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,agent_id,application_id,end_user_id,
                          session_id,scope,text,state,content_sha256
                     FROM memory_facts WHERE id=:i AND owner_id=:o""",
                i=fact_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'owner_id': r[1], 'agent_id': r[2],
                    'application_id': r[3], 'end_user_id': r[4],
                    'session_id': r[5], 'scope': r[6], 'text': r[7],
                    'state': r[8], 'sha256': r[9]}

    def memory_change_list(self, owner, state='PENDING', limit=100):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT c.id,c.fact_id,c.action,c.text,c.state,c.created_at,
                          f.text,f.state
                     FROM memory_fact_changes c
                     LEFT JOIN memory_facts f ON f.id=c.fact_id
                    WHERE c.owner_id=:o AND c.state=:s
                 ORDER BY c.created_at DESC LIMIT :n""",
                o=owner, s=state, n=min(int(limit), 200))
            return [{"id": r[0], "fact_id": r[1], "action": r[2],
                     "proposed_text": r[3], "state": r[4], "created_at": r[5],
                     "current_text": r[6], "fact_state": r[7]} for r in rows]

    def memory_change_decide(self, owner, change_id, action, actor):
        if action not in ('accept', 'reject'):
            raise CapabilityError('action must be accept or reject')
        revision = None
        fact_id = None
        with self.ledger._tx() as con:
            memory_index.lock_memory_write(con)
            rows = con.run(
                """SELECT fact_id,action FROM memory_fact_changes
                    WHERE id=:i AND owner_id=:o AND state='PENDING' FOR UPDATE""",
                i=change_id, o=owner)
            if not rows:
                raise CapabilityError('change not found or already decided')
            fact_id, kind = rows[0]
            con.run("""UPDATE memory_fact_changes SET state=:s,
                       decided_at=now(),decided_by=:a WHERE id=:i""",
                    s='ACCEPTED' if action == 'accept' else 'REJECTED',
                    a=actor, i=change_id)
            if action == 'accept' and kind == 'delete':
                fact = con.run(
                    """UPDATE memory_facts SET state='DELETED',
                           revision=revision+1, index_state='PENDING',
                           updated_at=now()
                       WHERE id=:f AND owner_id=:o AND state='ACTIVE'
                       RETURNING revision""", f=fact_id, o=owner)
                if not fact:
                    raise CapabilityError('fact is not active')
                revision = fact[0][0]
            con.run("""INSERT INTO memory_events(owner_id,fact_id,action,actor,detail)
                       VALUES(:o,:f,:a,:u,(:d)::jsonb)""",
                    o=owner, f=fact_id, a='change.' + action, u=actor,
                    d=json.dumps({'change_id': change_id, 'kind': kind}))
            if action == 'accept' and kind == 'delete':
                self._enqueue_memory_index(con, owner, 'fact', fact_id, 'delete',
                                           revision=revision)
        return {'id': change_id, 'state': 'ACCEPTED' if action == 'accept'
                else 'REJECTED'}

    def memory_fact_decide(self, owner, fact_id, action, actor):
        if action not in ('accept', 'reject'):
            raise CapabilityError('action must be accept or reject')
        target = 'ACTIVE' if action == 'accept' else 'DELETED'
        supersedes = None
        revision = 1
        with self.ledger._tx() as con:
            memory_index.lock_memory_write(con)
            rows = con.run(
                """SELECT state,supersedes,revision,memory_instance_id,application_id,end_user_id,session_id,scope FROM memory_facts
                    WHERE id=:i AND owner_id=:o FOR UPDATE""",
                i=fact_id, o=owner)
            if not rows or rows[0][0] != 'CANDIDATE':
                raise CapabilityError('candidate not found or already decided')
            supersedes = rows[0][1]
            if target == 'ACTIVE' and supersedes:
                old = con.run(
                    """SELECT state FROM memory_facts
                        WHERE id=:old AND owner_id=:o
                          AND memory_instance_id IS NOT DISTINCT FROM CAST(:m AS TEXT)
                          AND application_id IS NOT DISTINCT FROM CAST(:a AS TEXT)
                          AND end_user_id IS NOT DISTINCT FROM CAST(:e AS TEXT)
                          AND session_id IS NOT DISTINCT FROM CAST(:s AS TEXT)
                          AND scope=:sc FOR UPDATE""",
                    old=supersedes, o=owner, m=rows[0][3], a=rows[0][4],
                    e=rows[0][5], s=rows[0][6], sc=rows[0][7])
                if not old or old[0][0] != 'ACTIVE':
                    raise CapabilityError(
                        'superseded fact changed; review both candidates')
            rows = con.run(
                """UPDATE memory_facts
                      SET state=:t, index_state='PENDING', revision=revision+1,
                          updated_at=now()
                    WHERE id=:i AND owner_id=:o AND state='CANDIDATE'
                RETURNING revision""",
                t=target, i=fact_id, o=owner)
            if not rows:
                raise CapabilityError('candidate not found or already decided')
            revision = rows[0][0]
            if target == 'ACTIVE' and supersedes:
                old = con.run(
                    """UPDATE memory_facts
                          SET state='SUPERSEDED', superseded_by=:new,
                              revision=revision+1, index_state='PENDING',
                              updated_at=now()
                        WHERE id=:old AND owner_id=:o AND state='ACTIVE'
                    RETURNING revision""",
                    new=fact_id, old=supersedes, o=owner)
                if not old:
                    raise CapabilityError(
                        'superseded fact changed; review both candidates')
            con.run("""INSERT INTO memory_events(owner_id,fact_id,action,actor,detail)
                       VALUES(:o,:f,:a,:u,(:d)::jsonb)""",
                    o=owner, f=fact_id, a=action, u=actor,
                    d=json.dumps({'state': target,
                                  'supersedes': supersedes}))
            if target == 'ACTIVE':
                self._enqueue_memory_index(con, owner, 'fact', fact_id, 'upsert',
                                           revision=revision)
                if supersedes:
                    self._enqueue_memory_index(con, owner, 'fact', supersedes, 'delete',
                                               revision=old[0][0])
            else:
                self._enqueue_memory_index(con, owner, 'fact', fact_id, 'delete',
                                           revision=revision)
        return {'id': fact_id, 'state': target, 'revision': revision,
                'supersedes': supersedes}

    def memory_event_list(self, owner, fact_id=None, limit=100):
        with self.ledger._tx() as con:
            if fact_id:
                rows = con.run("""SELECT action,actor,detail,created_at
                                    FROM memory_events
                                   WHERE owner_id=:o AND fact_id=:f
                                ORDER BY created_at DESC LIMIT :n""",
                               o=owner, f=fact_id, n=min(int(limit), 200))
            else:
                rows = con.run("""SELECT action,actor,detail,created_at
                                    FROM memory_events
                                   WHERE owner_id=:o
                                ORDER BY created_at DESC LIMIT :n""",
                               o=owner, n=min(int(limit), 200))
            return [{'action': r[0], 'actor': r[1], 'detail': r[2],
                     'at': r[3]} for r in rows]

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
                  'long_term': bool(memory.get('long_term')),
                  'auto_extract': bool(memory.get('auto_extract')),
                  'scope': memory.get('scope')
                  if memory.get('scope') in ('session', 'long_term')
                  else 'long_term'}
        if memory['auto_extract'] and not memory[memory['scope']]:
            raise CapabilityError(
                'auto_extract requires the selected memory scope to be bound')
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
        approval_raw = raw.get('approval') or {}
        if not isinstance(approval_raw, dict):
            raise CapabilityError('approval binding must be an object')
        approval_tools = approval_raw.get('tools') or {}
        if not isinstance(approval_tools, dict):
            raise CapabilityError('approval.tools must be an object')
        return {'memory': memory, 'skill_version_ids': skills,
                'knowledge_version_ids': knowledge, 'mcp': mcp,
                'loop': normalize_loop(raw.get('loop')),
                'tools': {'code': bool(tools_raw.get('code')),
                          'browser': bool(tools_raw.get('browser'))},
                'approval': {'tools': {'code': bool(approval_tools.get('code')),
                                       'browser': bool(approval_tools.get('browser'))}}}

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
            'loop': normalize_loop(caps.get('loop')),
            'tools': caps.get('tools') or {'code': False, 'browser': False},
            'approval': caps.get('approval') or {
                'tools': {'code': False, 'browser': False}},
        }
