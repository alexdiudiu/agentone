"""Batch B WP2 capabilities: Memory, Skills, Knowledge and fixed MCP.

PostgreSQL implementation of the legacy product semantics; no SQLite, host
locks, local ledgers, Docker socket or host paths are used.  Version bindings
are frozen JSON in agent_versions.capabilities and validated here.
"""
import base64
import hashlib
import json
import re
import secrets
import uuid

from . import config, mcp as mcp_client, memory_index
from provider.task_ledger import _effective_tenant

MCP_SERVICE = 'runtime-docs-v1'
MCP_TOOLS = ('runtime_info', 'workspace_rules')
MCP_CATALOG_SHA = hashlib.sha256(json.dumps({
    'server_id': MCP_SERVICE, 'tools': list(MCP_TOOLS)},
    sort_keys=True, separators=(',', ':')).encode()).hexdigest()
BUILTIN_TOOLS = {
    'code': ('builtin-code-v1', 'Code Interpreter'),
    'browser': ('builtin-browser-v1', 'Browser'),
}
TOOL_MODES = ('inline', 'remote', 'managed')
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$')
MAX_MEMORY_KEYS = 32
MAX_MEMORY_VALUE = 32768
MAX_SKILL_BINDINGS = 100
MAX_KNOWLEDGE_BINDINGS = 500
MAX_KNOWLEDGE_BASES = 50
_KEEP_EMBEDDING = object()
MAX_KNOWLEDGE_DOCS_PER_BASE = 200
MAX_KNOWLEDGE_BASE_BYTES = 200 * 1024 * 1024
KNOWLEDGE_CHUNK_MIN, KNOWLEDGE_CHUNK_MAX = 200, 4000
KNOWLEDGE_OVERLAP_MAX = 500
MAX_MCP_CALLS_PER_TURN = 8
LOOP_LIMITS = {
    'max_steps': (6, 12),
    'max_model_calls': (6, 24),
    'max_tool_calls': (12, 64),
}
LOOP_MODES = ('standard', 'plan_execute', 'supervisor', 'router')
LOOP_TOOL_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$')


def _loop_personas(raw, key, maximum):
    items = raw.get(key) or []
    if not isinstance(items, list) or len(items) > maximum:
        raise CapabilityError('loop.%s must be a list of at most %d' % (key, maximum))
    out = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise CapabilityError('loop.%s entries must be objects' % key)
        name = str(item.get('name') or '').strip()
        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$', name) or name in seen:
            raise CapabilityError('loop.%s entry needs a unique name' % key)
        seen.add(name)
        prompt = str(item.get('system_prompt') or '')
        if len(prompt.encode()) > 4000:
            raise CapabilityError('loop.%s prompt too large' % key)
        tools = []
        for tool in item.get('tools') or []:
            tool = str(tool)
            if not LOOP_TOOL_NAME.match(tool):
                raise CapabilityError('invalid loop tool name')
            if tool not in tools:
                tools.append(tool)
        if len(tools) > 8:
            raise CapabilityError('too many loop tools')
        entry = {'name': name,
                 'description': str(item.get('description') or '')[:500],
                 'system_prompt': prompt, 'tools': tools}
        if key == 'subagents':
            steps = item.get('max_steps', 3)
            if type(steps) is not int or not 1 <= steps <= 6:
                raise CapabilityError('subagent max_steps must be 1-6')
            entry['max_steps'] = steps
        out.append(entry)
    return out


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
    mode = str(raw.get('mode') or 'standard')
    if mode not in LOOP_MODES:
        raise CapabilityError('loop.mode must be standard|plan_execute|supervisor|router')
    limits['mode'] = mode
    workspace_mode = str(raw.get('workspace_mode') or 'read_write')
    if workspace_mode not in ('off', 'read', 'read_write'):
        raise CapabilityError('loop.workspace_mode must be off|read|read_write')
    limits['workspace_mode'] = workspace_mode
    limits['self_check'] = bool(raw.get('self_check'))
    limits['subagents'] = _loop_personas(raw, 'subagents', 3)
    limits['routes'] = _loop_personas(raw, 'routes', 5)
    delegations = raw.get('max_delegations', 4)
    if type(delegations) is not int or not 1 <= delegations <= 8:
        raise CapabilityError('loop.max_delegations must be 1-8')
    limits['max_delegations'] = delegations
    if mode == 'supervisor' and not limits['subagents']:
        raise CapabilityError('supervisor loop requires at least one subagent')
    if mode == 'router' and not limits['routes']:
        raise CapabilityError('router loop requires at least one route')
    return limits

SCHEMA = """
CREATE TABLE IF NOT EXISTS tools (
  id TEXT PRIMARY KEY,
  owner_id TEXT,
  scope TEXT NOT NULL DEFAULT 'tenant',
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS tools_owner_name
  ON tools(COALESCE(owner_id,''), name);
CREATE TABLE IF NOT EXISTS tool_versions (
  id TEXT PRIMARY KEY,
  tool_id TEXT NOT NULL REFERENCES tools(id),
  seq INT NOT NULL,
  execution_mode TEXT NOT NULL DEFAULT 'managed',
  tool_kind TEXT,
  image TEXT,
  image_digest TEXT,
  command TEXT,
  input_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
  resource_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
  network_policy JSONB NOT NULL DEFAULT '{}'::jsonb,
  timeout_seconds INT NOT NULL DEFAULT 60,
  idle_ttl_seconds INT NOT NULL DEFAULT 0,
  approval_required BOOLEAN NOT NULL DEFAULT FALSE,
  checksum TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(tool_id, seq)
);
CREATE TABLE IF NOT EXISTS tool_sessions (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  agent_session_id TEXT NOT NULL,
  tool_version_id TEXT NOT NULL,
  tool_kind TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  runtime_ref TEXT,
  runtime_address TEXT,
  runtime_token TEXT,
  workspace_key TEXT,
  lease_until TIMESTAMPTZ,
  lease_owner TEXT,
  lease_fence BIGINT NOT NULL DEFAULT 0,
  idle_expires_at TIMESTAMPTZ,
  invocation_count INT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_used_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS runtime_address TEXT;
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS runtime_token TEXT;
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS lease_owner TEXT;
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS lease_fence BIGINT NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS tool_sessions_active
  ON tool_sessions(agent_session_id, tool_version_id)
  WHERE state IN ('ACTIVE','IDLE');
CREATE TABLE IF NOT EXISTS tool_invocations (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  tool_session_id TEXT NOT NULL,
  owner_id TEXT NOT NULL,
  turn_id TEXT,
  job_id TEXT,
  tool_version_id TEXT NOT NULL,
  invocation_key TEXT,
  managed_by TEXT NOT NULL DEFAULT 'job',
  args_sha256 TEXT,
  state TEXT NOT NULL DEFAULT 'STARTED',
  result_key TEXT,
  input_manifest JSONB,
  output_manifest JSONB,
  result JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
ALTER TABLE tool_invocations ADD COLUMN IF NOT EXISTS invocation_key TEXT;
ALTER TABLE tool_invocations ADD COLUMN IF NOT EXISTS managed_by TEXT NOT NULL DEFAULT 'job';
ALTER TABLE tool_invocations ADD COLUMN IF NOT EXISTS input_manifest JSONB;
ALTER TABLE tool_invocations ADD COLUMN IF NOT EXISTS output_manifest JSONB;
ALTER TABLE tool_invocations ADD COLUMN IF NOT EXISTS result JSONB;
CREATE UNIQUE INDEX IF NOT EXISTS tool_invocations_key
  ON tool_invocations(tool_session_id, invocation_key)
  WHERE invocation_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS tool_invocations_session
  ON tool_invocations(tool_session_id, created_at);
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
  total_chunks INT,
  progress_chunks INT,
  embedding_model TEXT,
  embedding_dim INT,
  collection TEXT,
  truncated BOOLEAN NOT NULL DEFAULT FALSE,
  omitted_chunks INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS knowledge_upload_staging (
  object_key TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  state TEXT NOT NULL DEFAULT 'PENDING',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS knowledge_upload_staging_pending
  ON knowledge_upload_staging(created_at) WHERE state='PENDING';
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
CREATE TABLE IF NOT EXISTS knowledge_bases (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  application_id TEXT,
  name TEXT NOT NULL,
  embedding_connection_id TEXT,
  chunk_size INT NOT NULL DEFAULT 800,
  chunk_overlap INT NOT NULL DEFAULT 100,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS knowledge_bases_owner
  ON knowledge_bases(owner_id, state);
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS base_id TEXT;
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'text';
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS original_name TEXT;
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS mime TEXT;
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS bytes BIGINT;
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS object_key TEXT;
CREATE INDEX IF NOT EXISTS knowledge_documents_base
  ON knowledge_documents(base_id);
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS parser TEXT NOT NULL DEFAULT 'text';
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS chunk_size INT;
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS chunk_overlap INT;
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS original_name TEXT;
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS mime TEXT;
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS bytes BIGINT;
ALTER TABLE knowledge_versions ADD COLUMN IF NOT EXISTS object_key TEXT;
ALTER TABLE skills ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS parameters JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS manifest JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS checksum TEXT;
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS size_bytes BIGINT NOT NULL DEFAULT 0;
ALTER TABLE skill_versions ADD COLUMN IF NOT EXISTS entry TEXT NOT NULL DEFAULT 'SKILL.md';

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
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS deployment_id TEXT;
ALTER TABLE memory_items ADD COLUMN IF NOT EXISTS project_id TEXT;
DROP INDEX IF EXISTS memory_items_instance_key;
CREATE UNIQUE INDEX IF NOT EXISTS memory_items_scope_key ON memory_items(
  owner_id, COALESCE(application_id, ''), COALESCE(end_user_id, ''),
  COALESCE(memory_instance_id, ''), (CASE WHEN memory_instance_id IS NULL THEN agent_id ELSE '' END),
  COALESCE(deployment_id, ''), COALESCE(project_id, ''),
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
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS deployment_id TEXT;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS project_id TEXT;
CREATE INDEX IF NOT EXISTS memory_facts_scope
  ON memory_facts(owner_id, memory_instance_id, deployment_id, end_user_id, session_id);
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS revision INT NOT NULL DEFAULT 1;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS supersedes TEXT;
ALTER TABLE memory_facts ADD COLUMN IF NOT EXISTS deletion_requested_at TIMESTAMPTZ;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS truncated BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS omitted_chunks INT;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS total_chunks INT;
ALTER TABLE knowledge_ingestions ADD COLUMN IF NOT EXISTS progress_chunks INT;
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
CREATE TABLE IF NOT EXISTS external_mcp_calls (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  server_id TEXT NOT NULL,
  tool TEXT NOT NULL,
  args_sha256 TEXT NOT NULL,
  turn_id TEXT,
  job_id TEXT,
  call_key TEXT,
  state TEXT NOT NULL DEFAULT 'STARTED',
  result JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS external_mcp_calls_key
  ON external_mcp_calls(tenant_id, call_key) WHERE call_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS external_mcp_calls_turn
  ON external_mcp_calls(turn_id, created_at);
CREATE TABLE IF NOT EXISTS mcp_servers (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  transport TEXT NOT NULL DEFAULT 'http',
  auth_ciphertext TEXT,
  timeout_seconds INT NOT NULL DEFAULT 15,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  tools JSONB NOT NULL DEFAULT '[]'::jsonb,
  catalog_sha256 TEXT,
  last_error TEXT,
  last_refreshed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(owner_id, name)
);
CREATE INDEX IF NOT EXISTS mcp_servers_owner ON mcp_servers(owner_id, state);
ALTER TABLE mcp_servers ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'tenant';
ALTER TABLE mcp_servers ALTER COLUMN owner_id DROP NOT NULL;
CREATE INDEX IF NOT EXISTS mcp_servers_builtin ON mcp_servers(scope, state);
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

    def _limit(self, key):
        from . import limits
        return limits.resolve(self.ledger, keys=[key]).get(
            key, limits.LIMIT_SPECS[key].default)

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-capability-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)
            from . import sandbox_templates, mcp_projection, sandbox_services
            for statement in (sandbox_templates.SCHEMA + mcp_projection.SCHEMA + sandbox_services.SCHEMA).strip().split(';\n'):
                if statement.strip():
                    con.run(statement)
            from . import tenancy
            tenancy.ensure_columns(con, tenancy.CAPABILITY_TABLES)
            tenancy.enable_rls(con)
            # The platform catalog is shared for reads. Tenant policies still
            # govern every write and all tenant-owned tools and versions.
            con.run("""DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies WHERE schemaname='public'
                    AND tablename='tools' AND policyname='builtin_tool_read'
                ) THEN
                    CREATE POLICY builtin_tool_read ON tools FOR SELECT
                        USING (scope='builtin' AND owner_id IS NULL);
                    CREATE POLICY builtin_tool_read ON tool_versions FOR SELECT
                        USING (EXISTS (
                            SELECT 1 FROM tools t
                            WHERE t.id=tool_versions.tool_id
                              AND t.tenant_id=tool_versions.tenant_id
                              AND t.scope='builtin' AND t.owner_id IS NULL
                        ));
                END IF;
            END $$;""")
            sandbox_templates.enable_catalog_reads(con)
            tenancy.ensure_app_role(con)
            # Legacy text documents join a per-owner default knowledge base.
            con.run("""
                INSERT INTO knowledge_bases(id,owner_id,tenant_id,name)
                SELECT 'kb-default-' || d.owner_id, d.owner_id,
                       COALESCE(MAX(d.tenant_id), 'default'), '默认知识库'
                  FROM knowledge_documents d
                 WHERE d.base_id IS NULL
                 GROUP BY d.owner_id
                ON CONFLICT (id) DO NOTHING""")
            con.run("""
                UPDATE knowledge_documents
                   SET base_id='kb-default-' || owner_id
                 WHERE base_id IS NULL""")
            con.run("""INSERT INTO mcp_services(id,name,catalog_sha256,tools,state)
                       VALUES(:i,:n,:h,(:t)::jsonb,'ACTIVE')
                       ON CONFLICT(id) DO NOTHING""",
                    i=MCP_SERVICE, n='AgentOne runtime docs',
                    h=MCP_CATALOG_SHA, t=json.dumps(list(MCP_TOOLS)))
            self._seed_builtin_mcp(con)
            self._seed_builtin_tools(con)
            sandbox_templates.seed(con)
            sandbox_services.SandboxServiceStore(self.ledger).backfill(con)
            if config.MCP_TOOL_PROJECTION:
                for item in con.run("SELECT id,owner_id FROM mcp_servers WHERE state='ACTIVE' AND tenant_id=:t AND scope='tenant' ORDER BY owner_id,id",t=config.TENANT_ID):
                    mcp_projection.sync(con, item[1], self._mcp_row(con, item[1], item[0]))
            from . import memory_index
            con.run("""INSERT INTO memory_generations(
                           collection,state,embedding_source,activated_at)
                       SELECT :c,'ACTIVE',:s,now()
                        WHERE NOT EXISTS (
                            SELECT 1 FROM memory_generations WHERE state='ACTIVE')
                       ON CONFLICT (collection) DO NOTHING""",
                    c=config.MEMORY_COLLECTION,
                    s=memory_index.embedding_source())

    @staticmethod
    def _seed_builtin_mcp(con):
        from . import mcp_server
        tools = mcp_server.tool_specs(sorted(mcp_server.TOOLS))
        digest = hashlib.sha256(json.dumps(
            tools, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        con.run("""INSERT INTO mcp_servers(
                       id,owner_id,tenant_id,name,url,transport,scope,
                       tools,catalog_sha256,state)
                   VALUES('builtin-mcp-platform',NULL,:t,'平台内置 MCP',
                          'builtin://platform','builtin','builtin',
                          (:tools)::jsonb,:h,'ACTIVE')
                   ON CONFLICT(id) DO UPDATE SET
                       tools=EXCLUDED.tools,
                       catalog_sha256=EXCLUDED.catalog_sha256,
                       state='ACTIVE',updated_at=now()""",
                t=config.TENANT_ID, tools=json.dumps(tools), h=digest)

    @staticmethod
    def _seed_builtin_tools(con):
        for kind, (version_id, label) in BUILTIN_TOOLS.items():
            tool_id = 'builtin-' + kind
            con.run("""INSERT INTO tools(id,owner_id,scope,name,description,state)
                       VALUES(:i,NULL,'builtin',:n,:d,'ACTIVE')
                       ON CONFLICT (id) DO NOTHING""",
                    i=tool_id, n=label, d=label + ' builtin tool')
            con.run("""INSERT INTO tool_versions(
                           id,tool_id,seq,execution_mode,tool_kind,image,
                           input_schema,timeout_seconds,state,checksum)
                       VALUES(:v,:t,1,'managed',:k,:img,'{}'::jsonb,60,'ACTIVE',:c)
                       ON CONFLICT (id) DO NOTHING""",
                    v=version_id, t=tool_id, k=kind,
                    img=(config.CODE_TOOL_IMAGE if kind == 'code'
                         else config.BROWSER_TOOL_IMAGE),
                    c=hashlib.sha256(version_id.encode()).hexdigest())

    def get_or_create_tool_session(self, owner, agent_session_id,
                                   tool_version_id):
        version = self.get_tool_version(owner, tool_version_id)
        with self.ledger._tx() as con:
            if config.SANDBOX_TEMPLATES and version.get('sandbox_template_version_id'):
                from . import sandbox_templates
                try:
                    template = sandbox_templates.version(con,version['sandbox_template_version_id'])
                    version = {**version, 'idle_ttl_seconds':template['idle_ttl_seconds']}
                except ValueError as exc:
                    raise CapabilityError(str(exc)) from None
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k='tool-session:' + str(agent_session_id) + ':' +
                    str(tool_version_id))
            rows = con.run(
                """SELECT id,state,runtime_ref,workspace_key,idle_expires_at,
                          runtime_address,runtime_token
                     FROM tool_sessions
                    WHERE owner_id=:o AND agent_session_id=:s
                      AND tool_version_id=:v AND state IN ('ACTIVE','IDLE')
                    ORDER BY created_at DESC LIMIT 1 FOR UPDATE""",
                o=owner, s=agent_session_id, v=tool_version_id)
            if rows:
                row = rows[0]
                if row[4] is not None and row[4] <= con.run("SELECT now()")[0][0]:
                    con.run("""UPDATE tool_sessions SET state='EXPIRED'
                                WHERE id=:i""", i=row[0])
                    rows = []
            if not rows:
                if version.get('binding_state', 'ACTIVE') != 'ACTIVE' or version['state'] != 'ACTIVE':
                    raise CapabilityError('tool is offline; new tool sessions are not allowed')
                if config.SANDBOX_TEMPLATES and version.get('sandbox_template_version_id'):
                    from . import sandbox_templates
                    try:
                        sandbox_templates.version(con, version['sandbox_template_version_id'], for_new=True, kind=version['tool_kind'])
                    except ValueError as exc:
                        raise CapabilityError(str(exc)) from None
                sid = _id()
                ttl = max(0, int(version.get('idle_ttl_seconds') or 0))
                con.run("""INSERT INTO tool_sessions(
                               id,tenant_id,owner_id,agent_session_id,
                               tool_version_id,tool_kind,state,
                               idle_expires_at,sandbox_template_version_id)
                           VALUES(:i,:t,:o,:s,:v,:k,'ACTIVE',
                                  CASE WHEN :ttl>0 THEN now()+make_interval(secs => :ttl)
                                       ELSE NULL END,:stv)""",
                        stv=version.get('sandbox_template_version_id'), i=sid, t=_effective_tenant(), o=owner, s=agent_session_id,
                        v=tool_version_id, k=version.get('tool_kind'),
                        ttl=ttl)
            else:
                sid = rows[0][0]
            ttl = max(0, int(version.get('idle_ttl_seconds') or 0))
            con.run("""UPDATE tool_sessions SET last_used_at=now(),
                          invocation_count=invocation_count+1,
                          idle_expires_at=CASE WHEN :ttl>0
                              THEN now()+make_interval(secs => :ttl)
                              ELSE idle_expires_at END
                        WHERE id=:i""", i=sid, ttl=ttl)
            data = con.run(
                """SELECT id,agent_session_id,tool_version_id,tool_kind,
                          state,runtime_ref,workspace_key,idle_expires_at,
                          invocation_count,created_at,last_used_at,
                          runtime_address,runtime_token,lease_fence,sandbox_template_version_id
                     FROM tool_sessions WHERE id=:i""", i=sid)[0]
        return {'id': data[0], 'agent_session_id': data[1],
                'tool_version_id': data[2], 'tool_kind': data[3],
                'state': data[4], 'runtime_ref': data[5],
                'workspace_key': data[6], 'idle_expires_at': data[7],
                'invocation_count': int(data[8]),
                'created_at': data[9], 'last_used_at': data[10],
                'runtime_address': data[11], 'runtime_token': data[12],
                'lease_fence': int(data[13]), 'sandbox_template_version_id': data[14]}

    def begin_tool_invocation(self, owner, tool_session_id, tool_version_id,
                              *, turn_id=None, job_id=None, args_sha256=None,
                              invocation_key=None, input_manifest=None,
                              managed_by='job'):
        """Register an invocation; a repeated invocation_key is idempotent.

        Returns ``{'id', 'state', 'existing', 'result', 'error'}``.  When
        ``existing`` is true the caller must not execute the tool again: a
        STARTED row belongs to another in-flight caller (conflict), while a
        terminal row carries the cached result.
        """
        import json as _json
        iid = _id()
        with self.ledger._tx() as con:
            if invocation_key:
                # Serialize same-key callers even before the unique index
                # settles the insert, so the loser sees the winner's row.
                con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                        k='tool-invocation:' + str(tool_session_id) + ':' +
                        str(invocation_key))
            rows = con.run(
                """INSERT INTO tool_invocations(
                       id,tenant_id,tool_session_id,owner_id,turn_id,job_id,
                       tool_version_id,invocation_key,managed_by,args_sha256,
                       input_manifest,state)
                   VALUES(:i,:t,:s,:o,:turn,:job,:v,:k,:mb,:h,(:m)::jsonb,'STARTED')
                   ON CONFLICT (tool_session_id, invocation_key)
                     WHERE invocation_key IS NOT NULL DO NOTHING
                   RETURNING id""",
                i=iid, t=_effective_tenant(), s=tool_session_id, o=owner,
                turn=turn_id, job=job_id, v=tool_version_id, h=args_sha256,
                k=invocation_key, mb=managed_by,
                m=_json.dumps(input_manifest) if input_manifest is not None else None)
            if rows:
                return {'id': iid, 'state': 'STARTED', 'existing': False,
                        'result': None, 'error': None}
            existing = con.run(
                """SELECT id,state,result,error FROM tool_invocations
                    WHERE tool_session_id=:s AND invocation_key=:k""",
                s=tool_session_id, k=invocation_key)[0]
        result = existing[2]
        if isinstance(result, str):
            try:
                result = _json.loads(result)
            except ValueError:
                pass
        return {'id': existing[0], 'state': existing[1],
                'existing': True, 'result': result,
                'error': existing[3]}

    def finish_tool_invocation(self, invocation_id, state, *, result_key=None,
                               error=None, result=None,
                               input_manifest=None, output_manifest=None):
        import json as _json
        if state not in ('SUCCEEDED', 'FAILED', 'CANCELLED', 'UNKNOWN',
                         'PARTIAL'):
            raise CapabilityError('invalid tool invocation state')
        with self.ledger._tx() as con:
            con.run("""UPDATE tool_invocations SET state=:st,result_key=:r,
                           error=:e,
                           result=COALESCE((:j)::jsonb,result),
                           input_manifest=COALESCE((:im)::jsonb,input_manifest),
                           output_manifest=COALESCE((:om)::jsonb,output_manifest),
                           finished_at=now()
                        WHERE id=:i AND state='STARTED'""",
                    st=state, r=result_key,
                    e=str(error or '')[:500] or None,
                    j=_json.dumps(result) if result is not None else None,
                    im=_json.dumps(input_manifest) if input_manifest is not None else None,
                    om=_json.dumps(output_manifest) if output_manifest is not None else None,
                    i=invocation_id)

    def list_tool_sessions(self, owner, agent_session_id=None):
        with self.ledger._tx() as con:
            if agent_session_id:
                rows = con.run(
                    """SELECT id,agent_session_id,tool_version_id,tool_kind,
                              state,runtime_ref,workspace_key,idle_expires_at,
                              invocation_count,created_at,last_used_at
                         FROM tool_sessions
                        WHERE owner_id=:o AND agent_session_id=:s
                        ORDER BY created_at DESC LIMIT 200""",
                    o=owner, s=agent_session_id)
            else:
                rows = con.run(
                    """SELECT id,agent_session_id,tool_version_id,tool_kind,
                              state,runtime_ref,workspace_key,idle_expires_at,
                              invocation_count,created_at,last_used_at
                         FROM tool_sessions WHERE owner_id=:o
                        ORDER BY created_at DESC LIMIT 200""", o=owner)
        return [{'id': r[0], 'agent_session_id': r[1], 'tool_version_id': r[2],
                 'tool_kind': r[3], 'state': r[4], 'runtime_ref': r[5],
                 'workspace_key': r[6], 'idle_expires_at': r[7],
                 'invocation_count': int(r[8]), 'created_at': r[9],
                 'last_used_at': r[10]} for r in rows]

    def bump_tool_session_lease(self, owner, session_id, ttl_seconds=3600):
        """Increment the session fence before starting/replacing a runtime."""
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_sessions
                       SET lease_fence=lease_fence+1,lease_owner=:o,
                           lease_until=now()+make_interval(secs => :ttl)
                    WHERE id=:i AND owner_id=:o
                      AND state IN ('ACTIVE','IDLE')
                    RETURNING lease_fence""",
                i=session_id, o=owner, ttl=max(60, int(ttl_seconds)))
        if not rows:
            raise CapabilityError('tool session not found or closed')
        return int(rows[0][0])

    def set_tool_session_runtime(self, owner, session_id, runtime_ref,
                                 runtime_address=None, runtime_token=None,
                                 lease_owner=None, fence=None):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_sessions SET runtime_ref=:r,runtime_address=:a,
                           runtime_token=:t,last_used_at=now(),
                           lease_owner=COALESCE(:l,lease_owner),
                           lease_until=now()+interval '1 hour',
                           lease_fence=GREATEST(lease_fence,COALESCE(:f,lease_fence))
                    WHERE id=:i AND owner_id=:o
                      AND state IN ('ACTIVE','IDLE')
                    RETURNING id,lease_fence""",
                r=runtime_ref, a=runtime_address, t=runtime_token, l=lease_owner,
                f=fence, i=session_id, o=owner)
        if not rows:
            raise CapabilityError('tool session not found or closed')
        return {'id': session_id, 'runtime_ref': runtime_ref,
                'runtime_address': runtime_address,
                'lease_fence': int(rows[0][1])}

    def get_tool_session(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_session_id,tool_version_id,tool_kind,
                          state,runtime_ref,runtime_address,idle_expires_at,
                          invocation_count,created_at,last_used_at,lease_fence,sandbox_template_version_id
                     FROM tool_sessions WHERE id=:i AND owner_id=:o""",
                i=session_id, o=owner)
        if not rows:
            raise CapabilityError('tool session not found')
        r = rows[0]
        return {'id': r[0], 'agent_session_id': r[1], 'tool_version_id': r[2],
                'tool_kind': r[3], 'state': r[4], 'runtime_ref': r[5],
                'runtime_address': r[6], 'idle_expires_at': r[7],
                'invocation_count': int(r[8]), 'created_at': r[9],
                'last_used_at': r[10], 'lease_fence': int(r[11]), 'sandbox_template_version_id': r[12]}

    def get_tool_session_runtime(self, owner, session_id):
        """Internal credential view for platform proxies (never user-facing)."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT runtime_address,runtime_token,runtime_ref,state,
                          lease_fence
                     FROM tool_sessions WHERE id=:i AND owner_id=:o""",
                i=session_id, o=owner)
        if not rows:
            raise CapabilityError('tool session not found')
        r = rows[0]
        if r[3] not in ('ACTIVE', 'IDLE'):
            raise CapabilityError('tool session closed')
        return {'address': r[0], 'token': r[1], 'ref': r[2], 'state': r[3],
                'fence': int(r[4])}

    def tool_session_runtimes(self):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,state,runtime_ref,runtime_address
                     FROM tool_sessions WHERE runtime_ref IS NOT NULL""")
        return [{'id': r[0], 'state': r[1], 'runtime_ref': r[2],
                 'runtime_address': r[3]} for r in rows]

    def clear_tool_session_runtime(self, session_id):
        with self.ledger._tx() as con:
            con.run("""UPDATE tool_sessions SET runtime_ref=NULL,
                           runtime_address=NULL WHERE id=:i""", i=session_id)

    def close_tool_session(self, owner, session_id):
        """Move to CLOSING; the caller stops the runtime then finalizes.

        CRITICAL is used only when no runtime exists, so ``CLOSED`` already
        reflects reality.  ``CLOSING`` keeps a failed stop visible to the
        reconciler instead of pretending the resources are gone.
        """
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_sessions
                       SET state=CASE WHEN runtime_ref IS NULL
                                      THEN 'CLOSED' ELSE 'CLOSING' END
                    WHERE id=:i AND owner_id=:o
                      AND state IN ('ACTIVE','IDLE') RETURNING id,state""",
                i=session_id, o=owner)
        if not rows:
            raise CapabilityError('tool session not found or already closed')
        return {'id': session_id, 'state': rows[0][1]}

    def finalize_tool_session_close(self, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_sessions
                       SET state='CLOSED',runtime_ref=NULL,runtime_address=NULL,
                           runtime_token=NULL
                    WHERE id=:i AND state='CLOSING' RETURNING id""",
                i=session_id)
        return bool(rows)

    def resolve_tool_invocation(self, owner, tool_session_id, invocation_id,
                                state, note=None):
        """Manual terminal resolution for UNKNOWN/PARTIAL invocations.

        UNKNOWN keeps its side effects; an operator records what happened
        after inspecting the workspace instead of retrying blindly.
        """
        if state not in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            raise CapabilityError('invalid resolution state')
        with self.ledger._tx() as con:
            owned = con.run(
                "SELECT 1 FROM tool_sessions WHERE id=:i AND owner_id=:o",
                i=tool_session_id, o=owner)
            if not owned:
                raise CapabilityError('tool session not found')
            rows = con.run(
                """UPDATE tool_invocations
                       SET state=:st,error=:e,finished_at=now()
                    WHERE id=:v AND tool_session_id=:s
                      AND state IN ('STARTED','UNKNOWN','PARTIAL')
                    RETURNING id""",
                st=state, e=str(note or '')[:500] or None,
                v=invocation_id, s=tool_session_id)
        if not rows:
            raise CapabilityError('invocation is not awaiting resolution')
        return {'id': invocation_id, 'state': state}

    def list_tool_invocations(self, owner, tool_session_id, limit=100):
        with self.ledger._tx() as con:
            owned = con.run(
                "SELECT 1 FROM tool_sessions WHERE id=:i AND owner_id=:o",
                i=tool_session_id, o=owner)
            if not owned:
                raise CapabilityError('tool session not found')
            rows = con.run(
                """SELECT id,tool_session_id,turn_id,job_id,tool_version_id,
                          args_sha256,state,result_key,error,created_at,
                          finished_at,invocation_key,input_manifest,
                          output_manifest
                     FROM tool_invocations WHERE tool_session_id=:s
                    ORDER BY created_at DESC LIMIT :n""",
                s=tool_session_id, n=max(1, min(int(limit), 500)))
        return [{'id': r[0], 'tool_session_id': r[1], 'turn_id': r[2],
                 'job_id': r[3], 'tool_version_id': r[4],
                 'args_sha256': r[5], 'state': r[6], 'result_key': r[7],
                 'error': r[8], 'created_at': r[9], 'finished_at': r[10],
                 'invocation_key': r[11], 'input_manifest': r[12],
                 'output_manifest': r[13]}
                for r in rows]

    def recover_stale_tool_invocations(self, limit=100,
                                       max_age_seconds=600):
        """Fail invocations whose owning API disappeared after STARTED.

        A resident invocation is owned by the API request that registered it.
        If that process dies, no worker hook will finish it; mark UNKNOWN so
        the evidence is visible and an operator can resolve it.
        """
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_invocations
                       SET state='UNKNOWN',
                           error='runtime recovery: API interrupted',
                           finished_at=now()
                    WHERE id IN (
                      SELECT id FROM tool_invocations
                       WHERE state='STARTED' AND managed_by='api'
                         AND created_at < now() - make_interval(secs => :age)
                       ORDER BY created_at FOR UPDATE SKIP LOCKED
                       LIMIT :n) RETURNING id""",
                age=max(60, int(max_age_seconds)),
                n=max(1, min(int(limit), 500)))
        return [r[0] for r in rows]

    def expire_tool_sessions(self, limit=100):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE tool_sessions SET state='EXPIRED'
                    WHERE id IN (
                      SELECT id FROM tool_sessions
                       WHERE state IN ('ACTIVE','IDLE')
                         AND idle_expires_at IS NOT NULL
                         AND idle_expires_at < now()
                       ORDER BY idle_expires_at FOR UPDATE SKIP LOCKED
                       LIMIT :n) RETURNING id""",
                n=max(1, min(int(limit), 500)))
        return [r[0] for r in rows]

    def list_tools(self, owner, source=None):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.owner_id,t.scope,t.name,t.description,t.state,
                          t.created_at,count(v.id),t.source,t.source_ref,
                          (SELECT s.name FROM mcp_servers s WHERE s.id=t.source_ref AND s.owner_id=:o)
                     FROM tools t LEFT JOIN tool_versions v ON v.tool_id=t.id
                    WHERE (t.scope='builtin' OR t.owner_id=:o)
                      AND t.state!='DELETED'
                    GROUP BY t.id ORDER BY t.scope DESC,t.name""", o=owner)
        return [{'id': r[0], 'owner_id': r[1], 'scope': r[2], 'name': r[3],
                 'description': r[4], 'state': r[5], 'created_at': r[6],
                 'version_count': int(r[7]), 'source':r[8], 'source_ref':r[9], 'source_name':r[10]} for r in rows
                if (config.MCP_TOOL_PROJECTION or r[8] != 'mcp') and (source is None or source == r[8])]

    @staticmethod
    def _tool_row(r):
        return {'id': r[0], 'owner_id': r[1], 'scope': r[2], 'name': r[3],
                'description': r[4], 'state': r[5], 'created_at': r[6],
                'source':r[7], 'source_ref':r[8]}

    def create_tool(self, owner, name, description=''):
        name = str(name or '').strip()
        if (not name or len(name.encode()) > 120
                or not re.match(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$', name)):
            raise CapabilityError('tool name required (alphanumeric, <=120)')
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            duplicate = con.run(
                "SELECT 1 FROM tools WHERE owner_id=:o AND source='native' AND name=:n AND state!='DELETED'",
                o=owner, n=name)
            if duplicate:
                raise CapabilityError('tool with this name already exists')
            tool_id = _id()
            con.run("""INSERT INTO tools(tenant_id,id,owner_id,scope,name,description)
                       VALUES(current_setting('app.tenant_id'),:i,:o,'tenant',:n,:d)""",
                    i=tool_id, o=owner, n=name, d=str(description or '')[:500])
        return self.get_tool(owner, tool_id)

    def get_tool(self, owner, tool_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,scope,name,description,state,created_at,source,source_ref
                     FROM tools WHERE id=:i AND (scope='builtin' OR owner_id=:o)
                       AND state!='DELETED'""", i=tool_id, o=owner)
        if not rows:
            raise CapabilityError('tool not found')
        return self._tool_row(rows[0])

    def create_tool_version(self, owner, tool_id, *, execution_mode='managed',
                            tool_kind=None, image=None, image_digest=None,
                            command=None, input_schema=None,
                            resource_profile=None, network_policy=None,
                            timeout_seconds=60, idle_ttl_seconds=0,
                            approval_required=False, sandbox_template_version_id=None):
        mode = str(execution_mode or 'managed')
        if mode not in TOOL_MODES:
            raise CapabilityError('execution_mode must be inline|remote|managed')
        if type(timeout_seconds) is not int or not 3 <= timeout_seconds <= 3600:
            raise CapabilityError('tool timeout must be 3-3600 seconds')
        if type(idle_ttl_seconds) is not int or not 0 <= idle_ttl_seconds <= 86400:
            raise CapabilityError('tool idle TTL must be 0-86400 seconds')
        schema = input_schema if isinstance(input_schema, dict) else {}
        resources = resource_profile if isinstance(resource_profile, dict) else {}
        network = network_policy if isinstance(network_policy, dict) else {}
        schema_limit = self._limit('tool_input_schema_max_bytes')
        if len(json.dumps(schema).encode()) > schema_limit:
            raise CapabilityError('tool input schema too large (<=%d bytes)' % schema_limit)
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            tool = con.run(
                """SELECT id,scope,owner_id,source FROM tools
                    WHERE id=:i AND state='ACTIVE'
                      AND (scope='builtin' OR owner_id=:o) FOR UPDATE""",
                i=tool_id, o=owner)
            if not tool:
                raise CapabilityError('tool not found')
            if tool[0][3] == 'mcp':
                raise CapabilityError('MCP projections are read-only; refresh the source catalog')
            if tool[0][1] == 'builtin':
                raise CapabilityError('builtin tool versions are platform managed')
            if sandbox_template_version_id:
                if mode != 'managed':
                    raise CapabilityError('only managed tools can reference sandbox templates')
                from . import sandbox_templates
                try:
                    sandbox_templates.version(con, sandbox_template_version_id, for_new=True, kind=tool_kind if tool_kind in ('code','browser') else None)
                except ValueError as exc:
                    raise CapabilityError(str(exc)) from None
            seq = con.run(
                "SELECT COALESCE(MAX(seq),0)+1 FROM tool_versions WHERE tool_id=:t",
                t=tool_id)[0][0]
            if int(seq) > self._limit('tool_versions_per_tool_max'):
                raise CapabilityError('tool version quota exceeded')
            vid = _id()
            payload = {'tool_id': tool_id, 'seq': seq, 'execution_mode': mode,
                       'tool_kind': tool_kind, 'image': image,
                       'image_digest': image_digest, 'command': command,
                       'input_schema': schema, 'resource_profile': resources,
                       'network_policy': network,
                       'timeout_seconds': timeout_seconds,
                       'idle_ttl_seconds': idle_ttl_seconds,
                       'approval_required': bool(approval_required),
                       'sandbox_template_version_id': sandbox_template_version_id}
            checksum = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            con.run("""INSERT INTO tool_versions(
                           tenant_id,id,tool_id,seq,execution_mode,tool_kind,image,
                           image_digest,command,input_schema,resource_profile,
                           network_policy,timeout_seconds,idle_ttl_seconds,
                           approval_required,checksum,sandbox_template_version_id)
                       VALUES(current_setting('app.tenant_id'),:i,:t,:n,:m,:k,:img,:dg,:cmd,(:s)::jsonb,
                              (:rp)::jsonb,(:np)::jsonb,:to,:ttl,:ar,:c,:stv)""",
                    i=vid, t=tool_id, n=seq, m=mode, k=tool_kind, img=image,
                    dg=image_digest, cmd=command, s=json.dumps(schema),
                    rp=json.dumps(resources), np=json.dumps(network),
                    to=timeout_seconds, ttl=idle_ttl_seconds,
                    ar=bool(approval_required), c=checksum, stv=sandbox_template_version_id)
        return self.get_tool_version(owner, vid)

    def list_tool_versions(self, owner, tool_id):
        with self.ledger._tx() as con:
            tool = con.run(
                """SELECT 1 FROM tools WHERE id=:i
                      AND (scope='builtin' OR owner_id=:o)""",
                i=tool_id, o=owner)
            if not tool:
                raise CapabilityError('tool not found')
            rows = con.run(
                """SELECT id,tool_id,seq,execution_mode,tool_kind,image,
                          image_digest,command,input_schema,resource_profile,
                          network_policy,timeout_seconds,idle_ttl_seconds,
                          approval_required,checksum,state,created_at,sandbox_template_version_id,sandbox_service_version_id,server_id,remote_name,catalog_sha256
                     FROM tool_versions WHERE tool_id=:t ORDER BY seq DESC""",
                t=tool_id)
        return [{'id': r[0], 'tool_id': r[1], 'seq': r[2],
                 'execution_mode': r[3], 'tool_kind': r[4], 'image': r[5],
                 'image_digest': r[6], 'command': r[7],
                 'input_schema': r[8] or {}, 'resource_profile': r[9] or {},
                 'network_policy': r[10] or {},
                 'timeout_seconds': int(r[11]),
                 'idle_ttl_seconds': int(r[12]),
                 'approval_required': bool(r[13]), 'checksum': r[14],
                 'state': r[15], 'created_at': r[16], 'sandbox_template_version_id': r[17], 'sandbox_service_version_id': r[18], 'server_id':r[19], 'remote_name':r[20], 'catalog_sha256':r[21]} for r in rows]

    def get_tool_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.id,v.tool_id,t.name,v.seq,v.execution_mode,
                          v.tool_kind,v.image,v.image_digest,v.command,
                          v.input_schema,v.resource_profile,v.network_policy,
                          v.timeout_seconds,v.idle_ttl_seconds,
                          v.approval_required,v.checksum,v.state,v.created_at,t.state,v.sandbox_template_version_id,v.sandbox_service_version_id,v.server_id,v.remote_name,v.catalog_sha256
                     FROM tool_versions v JOIN tools t ON t.id=v.tool_id
                    WHERE v.id=:i AND (t.scope='builtin' OR t.owner_id=:o)""",
                i=version_id, o=owner)
        if not rows:
            raise CapabilityError('tool version not found')
        r = rows[0]
        return {'id': r[0], 'tool_id': r[1], 'tool_name': r[2], 'seq': r[3],
                'execution_mode': r[4], 'tool_kind': r[5], 'image': r[6],
                'image_digest': r[7], 'command': r[8],
                'input_schema': r[9] or {}, 'resource_profile': r[10] or {},
                'network_policy': r[11] or {},
                'timeout_seconds': int(r[12]),
                'idle_ttl_seconds': int(r[13]),
                'approval_required': bool(r[14]), 'checksum': r[15],
                'state': r[16], 'created_at': r[17], 'binding_state': r[18],
                'sandbox_template_version_id': r[19],
                'sandbox_service_version_id': r[20],
                'server_id': r[21], 'remote_name':r[22], 'catalog_sha256':r[23]}

    # --------------------------------------------------------- tool usage
    def tool_usage(self, owner, tool_id, days=7):
        """Aggregate managed-tool invocations for the Tool Center (v58).

        Remote MCP calls keep their own tables; managed Code/Browser calls are
        the ones with durable Tool Session invocations.  A single unified
        audit event (`tool.invoke`) covers all three modes for call-chain
        inspection, while this summary answers "how is this tool behaving".
        """
        days = max(1, min(30, int(days or 7)))
        tool = self.get_tool(owner, tool_id)
        if tool.get('source') == 'mcp':
            from . import mcp_projection
            with self.ledger._tx() as con:
                return mcp_projection.usage(con, owner, tool, days)
        with self.ledger._tx() as con:
            tool = con.run(
                """SELECT id FROM tools WHERE id=:i
                      AND (scope='builtin' OR owner_id=:o) AND state!='DELETED'""",
                i=tool_id, o=owner)
            if not tool:
                raise CapabilityError('tool not found')
            per_version = con.run(
                """SELECT v.id,v.seq,v.tool_kind,v.state,
                          count(i.id) AS invocations,
                          count(i.id) FILTER (WHERE i.state='SUCCEEDED') AS ok,
                          count(i.id) FILTER (WHERE i.state='STARTED') AS running,
                          count(i.id) FILTER (WHERE i.state IN
                              ('FAILED','CANCELLED','UNKNOWN','PARTIAL')) AS failed,
                          COALESCE(percentile_cont(0.5) WITHIN GROUP (
                              ORDER BY EXTRACT(EPOCH FROM
                                  (i.finished_at-i.created_at))*1000)
                              FILTER (WHERE i.finished_at IS NOT NULL),0) AS p50,
                          COALESCE(percentile_cont(0.95) WITHIN GROUP (
                              ORDER BY EXTRACT(EPOCH FROM
                                  (i.finished_at-i.created_at))*1000)
                              FILTER (WHERE i.finished_at IS NOT NULL),0) AS p95,
                          COALESCE(sum(CASE
                              WHEN jsonb_typeof(i.input_manifest)='array'
                              THEN (SELECT COALESCE(sum((m->>'size')::bigint),0)
                                      FROM jsonb_array_elements(i.input_manifest) m)
                              ELSE 0 END),0) AS in_bytes,
                          COALESCE(sum(CASE
                              WHEN jsonb_typeof(i.output_manifest)='array'
                              THEN (SELECT COALESCE(sum((m->>'size')::bigint),0)
                                      FROM jsonb_array_elements(i.output_manifest) m)
                              ELSE 0 END),0) AS out_bytes,
                          max(i.created_at) AS last_at
                     FROM tool_versions v
                     LEFT JOIN tool_invocations i
                       ON i.tool_version_id=v.id AND i.owner_id=:o
                      AND i.created_at >= now()-make_interval(days => :d)
                    WHERE v.tool_id=:t
                    GROUP BY v.id,v.seq,v.tool_kind,v.state
                    ORDER BY v.seq DESC""",
                o=owner, d=days, t=tool_id)
            totals = con.run(
                """SELECT count(i.id),
                          count(i.id) FILTER (WHERE i.state='SUCCEEDED'),
                          count(i.id) FILTER (WHERE i.state='STARTED'),
                          count(i.id) FILTER (WHERE i.state IN
                              ('FAILED','CANCELLED','UNKNOWN','PARTIAL')),
                          COALESCE(percentile_cont(0.5) WITHIN GROUP (
                              ORDER BY EXTRACT(EPOCH FROM
                                  (i.finished_at-i.created_at))*1000)
                              FILTER (WHERE i.finished_at IS NOT NULL),0),
                          COALESCE(percentile_cont(0.95) WITHIN GROUP (
                              ORDER BY EXTRACT(EPOCH FROM
                                  (i.finished_at-i.created_at))*1000)
                              FILTER (WHERE i.finished_at IS NOT NULL),0),
                          max(i.created_at),
                          COALESCE(sum(CASE
                              WHEN jsonb_typeof(i.input_manifest)='array'
                              THEN (SELECT COALESCE(sum((m->>'size')::bigint),0)
                                      FROM jsonb_array_elements(i.input_manifest) m)
                              ELSE 0 END),0),
                          COALESCE(sum(CASE
                              WHEN jsonb_typeof(i.output_manifest)='array'
                              THEN (SELECT COALESCE(sum((m->>'size')::bigint),0)
                                      FROM jsonb_array_elements(i.output_manifest) m)
                              ELSE 0 END),0)
                     FROM tool_invocations i
                     JOIN tool_versions v ON v.id=i.tool_version_id
                    WHERE v.tool_id=:t AND i.owner_id=:o
                      AND i.created_at >= now()-make_interval(days => :d)""",
                t=tool_id, o=owner, d=days)
            recent = con.run(
                """SELECT i.id,i.tool_session_id,i.turn_id,i.tool_version_id,
                          i.state,i.created_at,i.finished_at,
                          jsonb_array_length(CASE
                              WHEN jsonb_typeof(i.output_manifest)='array'
                              THEN i.output_manifest ELSE '[]'::jsonb END)
                     FROM tool_invocations i
                     JOIN tool_versions v ON v.id=i.tool_version_id
                    WHERE v.tool_id=:t AND i.owner_id=:o
                      AND i.created_at >= now()-make_interval(days => :d)
                    ORDER BY i.created_at DESC LIMIT 10""",
                t=tool_id, o=owner, d=days)
        versions = []
        for r in per_version:
            versions.append({
                'id': r[0], 'seq': int(r[1]), 'tool_kind': r[2],
                'state': r[3], 'invocations': int(r[4]), 'succeeded': int(r[5]),
                'running': int(r[6]), 'failed': int(r[7]),
                'duration_ms': {'p50': float(r[8] or 0), 'p95': float(r[9] or 0)},
                'input_bytes': int(r[10]), 'output_bytes': int(r[11]),
                'last_invocation_at': r[12]})
        t = totals[0]
        invocations = int(t[0])
        succeeded = int(t[1])
        failed = int(t[3])
        terminal = succeeded + failed
        summary = {
            'tool_id': tool_id, 'window_days': days,
            'invocations': invocations, 'succeeded': succeeded,
            'running': int(t[2]), 'failed': failed,
            'success_rate': (round(succeeded / terminal, 4)
                             if terminal else None),
            'duration_ms': {'p50': float(t[4] or 0), 'p95': float(t[5] or 0)},
            'last_invocation_at': t[6],
            'input_bytes': int(t[7] or 0), 'output_bytes': int(t[8] or 0),
        }
        recent_items = [{
            'id': r[0], 'tool_session_id': r[1], 'turn_id': r[2],
            'tool_version_id': r[3], 'state': r[4], 'created_at': r[5],
            'finished_at': r[6], 'outputs': int(r[7] or 0)} for r in recent]
        return {'summary': summary, 'versions': versions,
                'recent': recent_items}

    # ------------------------------------------------------------- skills
    def create_skill(self, owner, name, content):
        name = str(name or '').strip()
        if name.startswith('__deleted_skill__:'):
            raise CapabilityError('该名称前缀为系统保留')
        if not name or len(name.encode()) > 120:
            raise CapabilityError('skill name required (<=120 bytes)')
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('skill content required')
        if len(content.encode()) > self._limit('skill_content_max_bytes'):
            raise CapabilityError('skill content too large')
        with self.ledger._tx() as con:
            sid, vid = _id(), _id()
            con.run("""INSERT INTO skills(tenant_id,id,owner_id,name,content)
                       VALUES(current_setting('app.tenant_id'),:i,:o,:n,:c)""", i=sid, o=owner, n=name, c=content)
            con.run("""INSERT INTO skill_versions(tenant_id,id,skill_id,seq,content,
                       content_sha256) VALUES(current_setting('app.tenant_id'),:v,:s,1,:c,:h)""",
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
        if len(content.encode()) > self._limit('skill_content_max_bytes'):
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
            if int(seq) > self._limit('skill_versions_per_skill_max'):
                raise CapabilityError('skill version quota exceeded')
            vid = _id()
            con.run("""INSERT INTO skill_versions(tenant_id,id,skill_id,seq,content,
                       content_sha256) VALUES(current_setting('app.tenant_id'),:v,:s,:n,:c,:h)""",
                    v=vid, s=skill_id, n=seq, c=content, h=digest)
            return {'id': vid, 'seq': seq, 'skill_revision': revision,
                    'content_sha256': digest}

    def list_skill_versions(self, owner, skill_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.seq,v.content_sha256,v.state,
                                     v.created_at,v.description,v.checksum,
                                     v.size_bytes,v.manifest,v.parameters
                              FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                              WHERE v.skill_id=:s AND s.owner_id=:o
                              ORDER BY v.seq DESC""", s=skill_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'content_sha256': r[2],
                     'state': r[3], 'created_at': r[4],
                     'description': r[5] or '', 'checksum': r[6],
                     'bytes': int(r[7] or 0),
                     'files': len((r[8] or {}).get('files') or []),
                     'parameters': r[9] or {}} for r in rows]

    def skill_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT v.id,v.skill_id,s.name,v.seq,v.content,
                                     v.content_sha256,v.state,s.state,v.description,
                                     v.parameters,v.manifest,v.checksum
                              FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                              WHERE v.id=:i AND s.owner_id=:o""",
                           i=version_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'skill_id': r[1], 'name': r[2], 'seq': r[3],
                    'content': r[4], 'content_sha256': r[5], 'state': r[6],
                    'binding_state': r[7], 'description': r[8] or '',
                    'parameters': r[9] or {}, 'manifest': r[10] or {},
                    'checksum': r[11]}

    # ---------------------------------------------------------- knowledge
    def _enqueue_knowledge_ingest(self, owner, version_id, force=False,
                                  connection=None):
        payload = {'kind': 'knowledge_ingest', 'action': 'upsert',
                   'owner_id': owner, 'version_id': version_id}
        key = 'kb-ingest:%s' % version_id
        if force:
            key += ':attempt:' + _id()
        try:
            return self.ledger.enqueue('knowledge_ingest', payload,
                                       tenant=owner, idempotency_key=key,
                                       connection=connection)
        except Exception:
            # A standalone retry is repairable; when called inside the
            # document transaction, failure must roll the document back.
            if connection is not None:
                raise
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

    @staticmethod
    def _chunk_settings(size, overlap):
        size = int(size if size is not None else 800)
        overlap = int(overlap if overlap is not None else 100)
        if not KNOWLEDGE_CHUNK_MIN <= size <= KNOWLEDGE_CHUNK_MAX:
            raise CapabilityError('chunk_size must be %d-%d'
                                  % (KNOWLEDGE_CHUNK_MIN, KNOWLEDGE_CHUNK_MAX))
        if not 0 <= overlap <= min(KNOWLEDGE_OVERLAP_MAX, size // 2):
            raise CapabilityError('chunk_overlap must be 0-%d and < chunk_size/2'
                                  % KNOWLEDGE_OVERLAP_MAX)
        return size, overlap

    def stage_knowledge_object(self, owner, object_key):
        with self.ledger._tx() as con:
            con.run("""INSERT INTO knowledge_upload_staging(
                           object_key,owner_id,tenant_id)
                       VALUES(:k,:o,:t) ON CONFLICT (object_key) DO NOTHING""",
                    k=object_key, o=owner, t=_effective_tenant())

    def commit_knowledge_object(self, owner, object_key):
        with self.ledger._tx() as con:
            con.run("""UPDATE knowledge_upload_staging SET state='COMMITTED',
                           updated_at=now()
                        WHERE object_key=:k AND owner_id=:o""",
                    k=object_key, o=owner)

    def discard_knowledge_object(self, owner, object_key):
        with self.ledger._tx() as con:
            con.run("""DELETE FROM knowledge_upload_staging
                        WHERE object_key=:k AND owner_id=:o
                          AND state<>'COMMITTED'""", k=object_key, o=owner)

    def stale_knowledge_objects(self, limit=100, older_minutes=60):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.object_key,s.owner_id
                     FROM knowledge_upload_staging s
                    WHERE s.state='PENDING'
                      AND s.created_at < now()-make_interval(mins => :m)
                      AND NOT EXISTS (SELECT 1 FROM knowledge_documents d
                                       WHERE d.object_key=s.object_key)
                      AND NOT EXISTS (SELECT 1 FROM knowledge_versions v
                                       WHERE v.object_key=s.object_key)
                    ORDER BY s.created_at LIMIT :n""",
                m=int(older_minutes), n=int(limit))
        return [{'object_key': r[0], 'owner_id': r[1]} for r in rows]

    def stale_skill_versions(self, limit=100, older_minutes=60):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.id,v.skill_id,s.owner_id,v.manifest
                     FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                    WHERE v.state IN ('PENDING','FAILED')
                      AND v.created_at < now()-make_interval(mins => :m)
                    ORDER BY v.created_at LIMIT :n""",
                m=int(older_minutes), n=int(limit))
        return [{'version_id': r[0], 'skill_id': r[1],
                 'owner_id': r[2],
                 'manifest': (r[3] or {}).get('files') or []}
                for r in rows]

    def _default_base(self, con, owner):
        base_id = 'kb-default-' + str(owner)
        con.run("""INSERT INTO knowledge_bases(id,owner_id,tenant_id,name)
                       VALUES(:i,:o,:t,'默认知识库')
                    ON CONFLICT (id) DO NOTHING""",
                i=base_id, o=owner, t=_effective_tenant())
        rows = con.run("""SELECT chunk_size,chunk_overlap,embedding_connection_id
                            FROM knowledge_bases WHERE id=:i AND state='ACTIVE'""",
                       i=base_id)
        if not rows:
            raise CapabilityError('default knowledge base is unavailable')
        return base_id, rows[0][0], rows[0][1], rows[0][2]

    def create_document(self, owner, title, content, application_id=None,
                        end_user_id=None, embedding_connection_id=None):
        title = str(title or '').strip()
        if not title or len(title.encode()) > 160:
            raise CapabilityError('document title required (<=160 bytes)')
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('document content required')
        if len(content.encode()) > self._limit('knowledge_document_content_max_bytes'):
            raise CapabilityError('document content too large')
        if end_user_id and not application_id:
            raise CapabilityError('private knowledge requires an application')
        with self.ledger._tx() as con:
            if embedding_connection_id is not None:
                from .lifecycle import lock_owner
                lock_owner(con, owner)
                self._check_knowledge_embedding(con, owner, embedding_connection_id)
            base_id, chunk_size, chunk_overlap, base_embedding = \
                self._default_base(con, owner)
            if embedding_connection_id is None:
                embedding_connection_id = base_embedding
            did, vid = _id(), _id()
            con.run("""INSERT INTO knowledge_documents(tenant_id,id,owner_id,application_id,
                       end_user_id,title,content,base_id,source_type,bytes)
                       VALUES(current_setting('app.tenant_id'),:i,:o,:a,:u,:t,:c,:b,'text',:n)""",
                    i=did, o=owner, a=application_id, u=end_user_id,
                    t=title, c=content, b=base_id, n=len(content.encode()))
            con.run("""INSERT INTO knowledge_versions(tenant_id,id,document_id,seq,content,
                       content_sha256,embedding_connection_id,parser,chunk_size,
                       chunk_overlap) VALUES(current_setting('app.tenant_id'),:v,:d,1,:c,:h,:e,'text',:s,:o2)""",
                    v=vid, d=did, c=content, h=_sha(content), e=embedding_connection_id,
                    s=chunk_size, o2=chunk_overlap)
            result = {'id': did, 'version_id': vid, 'title': title, 'seq': 1,
                      'base_id': base_id, 'parser': 'text'}
        self._enqueue_knowledge_ingest(owner, version_id=vid)
        return result

    # --------------------------------------------------------- skill packages
    SKILL_MAX_FILES = 50
    SKILL_MAX_BYTES = 5 * 1024 * 1024

    @classmethod
    def _skill_files(cls, files, max_files=SKILL_MAX_FILES, max_bytes=SKILL_MAX_BYTES):
        out = []
        seen = set()
        total = 0
        if len(files or []) > max_files:
            raise CapabilityError('skill package exceeds %d files' % max_files)
        for item in files or []:
            path = str((item or {}).get('path') or '').strip()
            parts = path.split('/')
            if (not path or path.startswith('/') or '..' in parts
                    or not re.match(r'^[A-Za-z0-9._/-]{1,200}$', path)):
                raise CapabilityError('invalid skill file path')
            if path in seen:
                raise CapabilityError('duplicate skill file path')
            seen.add(path)
            try:
                raw = base64.b64decode(str(item.get('content_b64') or ''),
                                       validate=True)
            except Exception:
                raise CapabilityError('invalid skill file content')
            total += len(raw)
            if total > max_bytes:
                raise CapabilityError('skill package exceeds %d bytes' % max_bytes)
            out.append({'path': path,
                        'sha256': hashlib.sha256(raw).hexdigest(),
                        'bytes': len(raw)})
        return out

    @staticmethod
    def _skill_checksum(instructions, parameters, files):
        payload = json.dumps({'instructions': instructions,
                              'parameters': parameters, 'files': files},
                             sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(payload.encode()).hexdigest()

    def _skill_parameters(self, parameters):
        parameters = parameters if parameters is not None else {}
        if not isinstance(parameters, dict):
            raise CapabilityError('skill parameters must be a JSON object')
        parameter_limit = self._limit('skill_parameters_max_bytes')
        if len(json.dumps(parameters).encode()) > parameter_limit:
            raise CapabilityError('skill parameters schema too large (<=%d bytes)' % parameter_limit)
        return parameters

    def create_skill_package(self, owner, name, description, instructions,
                             parameters, files, state='ACTIVE'):
        if state not in ('ACTIVE', 'PENDING'):
            raise CapabilityError('invalid skill version state')
        name = str(name or '').strip()
        if name.startswith('__deleted_skill__:'):
            raise CapabilityError('该名称前缀为系统保留')
        if not name or len(name.encode()) > 120:
            raise CapabilityError('skill name required (<=120 bytes)')
        instructions = str(instructions or '')
        if not instructions.strip():
            raise CapabilityError('skill instructions required')
        if len(instructions.encode()) > self._limit('skill_content_max_bytes'):
            raise CapabilityError('skill content too large')
        parameters = self._skill_parameters(parameters)
        manifest = self._skill_files(files, self._limit('skill_package_max_files'), self._limit('skill_package_max_bytes'))
        checksum = self._skill_checksum(instructions, parameters, manifest)
        size = sum(item['bytes'] for item in manifest)
        with self.ledger._tx() as con:
            duplicate = con.run(
                "SELECT 1 FROM skills WHERE owner_id=:o AND name=:n",
                o=owner, n=name)
            if duplicate:
                raise CapabilityError('skill with this name already exists')
            sid, vid = _id(), _id()
            con.run("""INSERT INTO skills(tenant_id,id,owner_id,name,description,content)
                       VALUES(current_setting('app.tenant_id'),:i,:o,:n,:d,:c)""",
                    i=sid, o=owner, n=name, d=str(description or '')[:500],
                    c=instructions)
            con.run("""INSERT INTO skill_versions(
                           tenant_id,id,skill_id,seq,content,content_sha256,description,
                           parameters,manifest,checksum,size_bytes,entry,state)
                       VALUES(current_setting('app.tenant_id'),:v,:s,1,:c,:h,:d,(:p)::jsonb,(:m)::jsonb,:ck,:b,'SKILL.md',:st)""",
                    v=vid, s=sid, c=instructions, h=_sha(instructions),
                    d=str(description or '')[:500],
                    p=json.dumps(parameters), m=json.dumps({'files': manifest}),
                    ck=checksum, b=size, st=state)
        return {'id': sid, 'version_id': vid, 'seq': 1, 'checksum': checksum,
                'files': len(manifest), 'bytes': size}

    def create_skill_version_package(self, owner, skill_id, instructions,
                                     parameters, files, description=None,
                                     state='ACTIVE'):
        if state not in ('ACTIVE', 'PENDING'):
            raise CapabilityError('invalid skill version state')
        instructions = str(instructions or '')
        if not instructions.strip():
            raise CapabilityError('skill instructions required')
        if len(instructions.encode()) > self._limit('skill_content_max_bytes'):
            raise CapabilityError('skill content too large')
        parameters = self._skill_parameters(parameters)
        manifest = self._skill_files(files, self._limit('skill_package_max_files'), self._limit('skill_package_max_bytes'))
        checksum = self._skill_checksum(instructions, parameters, manifest)
        size = sum(item['bytes'] for item in manifest)
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run(
                """SELECT name,description FROM skills
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' FOR UPDATE""",
                i=skill_id, o=owner)
            if not rows:
                raise CapabilityError('skill not found')
            seq = con.run(
                """SELECT COALESCE(MAX(seq),0)+1 FROM skill_versions
                    WHERE skill_id=:s""", s=skill_id)[0][0]
            if int(seq) > self._limit('skill_versions_per_skill_max'):
                raise CapabilityError('skill version quota exceeded')
            description = (str(description) if description is not None
                           else rows[0][1] or '')[:500]
            vid = _id()
            con.run("""INSERT INTO skill_versions(
                           tenant_id,id,skill_id,seq,content,content_sha256,description,
                           parameters,manifest,checksum,size_bytes,entry,state)
                       VALUES(current_setting('app.tenant_id'),:v,:s,:n,:c,:h,:d,(:p)::jsonb,(:m)::jsonb,:ck,:b,'SKILL.md',:st)""",
                    v=vid, s=skill_id, n=seq, c=instructions,
                    h=_sha(instructions), d=description,
                    p=json.dumps(parameters), m=json.dumps({'files': manifest}),
                    ck=checksum, b=size, st=state)
            con.run("""UPDATE skills SET content=:c,description=:d,
                          revision=revision+1,updated_at=now()
                        WHERE id=:i""",
                    c=instructions, d=description, i=skill_id)
        return {'id': skill_id, 'version_id': vid, 'seq': seq,
                'checksum': checksum, 'files': len(manifest), 'bytes': size}

    def set_skill_version_state(self, owner, version_id, state):
        if state not in ('ACTIVE', 'FAILED'):
            raise CapabilityError('invalid skill version state')
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run(
                """UPDATE skill_versions v SET state=:st
                     FROM skills s
                    WHERE v.id=:v AND v.skill_id=s.id AND s.owner_id=:o
                      AND v.state IN ('PENDING','FAILED')
                    RETURNING v.id""", st=state, v=version_id, o=owner)
            if not rows:
                raise CapabilityError('skill version is not pending')
        return {'id': version_id, 'state': state}

    def skill_package_detail(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.id,v.skill_id,s.name,v.seq,v.content,
                          v.content_sha256,v.description,v.parameters,v.manifest,
                          v.checksum,v.size_bytes,v.entry,v.state,v.created_at
                     FROM skill_versions v JOIN skills s ON s.id=v.skill_id
                    WHERE v.id=:i AND s.owner_id=:o""",
                i=version_id, o=owner)
        if not rows:
            raise CapabilityError('skill version not found')
        r = rows[0]
        return {'id': r[0], 'skill_id': r[1], 'name': r[2], 'seq': r[3],
                'instructions': r[4], 'content_sha256': r[5],
                'description': r[6], 'parameters': r[7] or {},
                'files': (r[8] or {}).get('files') or [], 'checksum': r[9],
                'bytes': int(r[10] or 0), 'entry': r[11], 'state': r[12],
                'created_at': r[13]}

    def skill_usage(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT 'draft',d.agent_id,a.name,d.updated_at
                     FROM agent_drafts d JOIN platform_agents a ON a.id=d.agent_id
                    WHERE d.owner_id=:o
                      AND d.capabilities->'skill_version_ids' ? CAST(:v AS text)
                   UNION ALL
                   SELECT 'version',v.id,a.name,v.created_at
                     FROM agent_versions v JOIN platform_agents a ON a.id=v.agent_id
                    WHERE v.owner_id=:o
                      AND v.capabilities->'skill_version_ids' ? CAST(:v AS text)
                   UNION ALL
                   SELECT 'deployment',p.id,p.name,p.updated_at
                     FROM agent_deployments p
                     JOIN agent_versions v ON v.id=p.active_version_id
                    WHERE p.owner_id=:o AND p.state<>'DELETED'
                      AND v.capabilities->'skill_version_ids' ? CAST(:v AS text)""",
                o=owner, v=version_id)
        return [{'kind': r[0], 'id': r[1], 'name': r[2], 'at': r[3]}
                for r in rows]

    def skill_diff(self, owner, version_id, from_seq=None):
        import difflib
        current = self.skill_package_detail(owner, version_id)
        seq = int(from_seq) if from_seq is not None else int(current['seq']) - 1
        if seq < 1:
            return {'from_seq': None, 'instructions': [],
                    'files_added': [f['path'] for f in current['files']],
                    'files_removed': [], 'files_changed': []}
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.content,v.manifest FROM skill_versions v
                     JOIN skills s ON s.id=v.skill_id
                    WHERE v.skill_id=:s AND v.seq=:n AND s.owner_id=:o""",
                s=current['skill_id'], n=seq, o=owner)
        if not rows:
            raise CapabilityError('previous version not found')
        before = rows[0][0]
        before_files = {f['path']: f['sha256']
                        for f in (rows[0][1] or {}).get('files') or []}
        after_files = {f['path']: f['sha256'] for f in current['files']}
        instructions = list(difflib.unified_diff(
            (before or '').splitlines(), current['instructions'].splitlines(),
            fromfile='v%s' % seq, tofile='v%s' % current['seq'], lineterm=''))
        return {'from_seq': seq,
                'instructions': instructions[:400],
                'files_added': sorted(set(after_files) - set(before_files)),
                'files_removed': sorted(set(before_files) - set(after_files)),
                'files_changed': sorted(path for path in set(after_files)
                                        & set(before_files)
                                        if after_files[path] != before_files[path])}

    @staticmethod
    def _validate_parameters(schema, value):
        errors = []
        if not schema:
            return errors
        if not isinstance(value, dict):
            return ['参数必须是 JSON 对象']
        properties = schema.get('properties') or {}
        for name in schema.get('required') or []:
            if name not in value:
                errors.append('缺少必填参数：%s' % name)
        types = {'string': str, 'number': (int, float), 'integer': int,
                 'boolean': bool, 'object': dict, 'array': list}
        for name, spec in properties.items():
            if name not in value or not isinstance(spec, dict):
                continue
            expected = spec.get('type')
            if expected in types:
                sample = value[name]
                check = types[expected]
                if expected in ('number', 'integer') and isinstance(sample, bool):
                    errors.append('参数 %s 类型应为 %s' % (name, expected))
                elif not isinstance(sample, check):
                    errors.append('参数 %s 类型应为 %s' % (name, expected))
            if spec.get('enum') is not None and value[name] not in spec['enum']:
                errors.append('参数 %s 不在允许值内' % name)
        return errors

    def test_skill_package(self, owner, version_id, params):
        detail = self.skill_package_detail(owner, version_id)
        params = params if isinstance(params, dict) else {}
        errors = self._validate_parameters(detail['parameters'], params)
        return {'ok': not errors, 'errors': errors,
                'instructions': detail['instructions'],
                'files': [f['path'] for f in detail['files']],
                'checksum': detail['checksum']}

    # ------------------------------------------------------ knowledge bases
    def create_base(self, owner, name, embedding_connection_id=None,
                    chunk_size=800, chunk_overlap=100, application_id=None):
        name = str(name or '').strip()
        if not name or len(name.encode()) > 120:
            raise CapabilityError('knowledge base name required (<=120 bytes)')
        size, overlap = self._chunk_settings(chunk_size, chunk_overlap)
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            if embedding_connection_id is not None:
                self._check_knowledge_embedding(con, owner, embedding_connection_id)
            duplicate = con.run(
                """SELECT 1 FROM knowledge_bases
                    WHERE owner_id=:o AND state='ACTIVE' AND name=:n
                      AND COALESCE(application_id,'')=COALESCE(:a,'')""",
                o=owner, n=name, a=application_id)
            if duplicate:
                raise CapabilityError('knowledge base with this name already exists')
            base_id = _id()
            con.run(
                """INSERT INTO knowledge_bases(
                       id,owner_id,tenant_id,application_id,name,
                       embedding_connection_id,chunk_size,chunk_overlap)
                   VALUES(:i,:o,:t,:a,:n,:e,:s,:ov)""",
                i=base_id, o=owner, t=_effective_tenant(), a=application_id,
                n=name, e=embedding_connection_id, s=size, ov=overlap)
            rows = con.run(
                """SELECT id,owner_id,application_id,name,embedding_connection_id,
                          chunk_size,chunk_overlap,state,created_at
                     FROM knowledge_bases WHERE id=:i""", i=base_id)
        return self._row_base(rows[0])

    @staticmethod
    def _row_base(r, documents=0, bytes_used=0, ready_documents=0, chunks=0):
        return {'id': r[0], 'owner_id': r[1], 'application_id': r[2],
                'name': r[3], 'embedding_connection_id': r[4],
                'chunk_size': int(r[5]), 'chunk_overlap': int(r[6]),
                'state': r[7], 'created_at': r[8],
                'documents': int(documents), 'bytes': int(bytes_used or 0),
                'ready_documents': int(ready_documents or 0),
                'chunk_count': int(chunks or 0)}

    @staticmethod
    def _base_stats(con, owner):
        rows = con.run(
            """SELECT d.base_id,
                      COUNT(DISTINCT d.id) FILTER (WHERE d.state='ACTIVE'),
                      COUNT(DISTINCT d.id) FILTER (WHERE d.state='ACTIVE' AND i.state='READY'),
                      COALESCE(SUM(i.chunk_count) FILTER (WHERE d.state='ACTIVE'),0)
                 FROM knowledge_documents d
                 LEFT JOIN LATERAL (
                     SELECT v.id FROM knowledge_versions v
                      WHERE v.document_id=d.id AND v.state='ACTIVE'
                      ORDER BY v.seq DESC LIMIT 1) lv ON TRUE
                 LEFT JOIN knowledge_ingestions i ON i.version_id=lv.id
                WHERE d.owner_id=:o AND d.state!='DELETED'
                GROUP BY d.base_id""", o=owner)
        return {r[0]: (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)) for r in rows}

    def list_bases(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT b.id,b.owner_id,b.application_id,b.name,
                          b.embedding_connection_id,b.chunk_size,b.chunk_overlap,
                          b.state,b.created_at,COUNT(d.id),
                          COALESCE(SUM(d.bytes),0)
                     FROM knowledge_bases b
                     LEFT JOIN knowledge_documents d
                       ON d.base_id=b.id AND d.state!='DELETED'
                    WHERE b.owner_id=:o AND b.state!='DELETED'
                    GROUP BY b.id ORDER BY b.created_at DESC""",
                o=owner)
            stats = self._base_stats(con, owner)
        out = []
        for r in rows:
            _, ready, chunks = stats.get(r[0], (0, 0, 0))
            out.append(self._row_base(r[:9], r[9], r[10], ready, chunks))
        return out

    def get_base(self, owner, base_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT b.id,b.owner_id,b.application_id,b.name,
                          b.embedding_connection_id,b.chunk_size,b.chunk_overlap,
                          b.state,b.created_at,COUNT(d.id),
                          COALESCE(SUM(d.bytes),0)
                     FROM knowledge_bases b
                     LEFT JOIN knowledge_documents d
                       ON d.base_id=b.id AND d.state!='DELETED'
                    WHERE b.id=:i AND b.owner_id=:o AND b.state!='DELETED'
                    GROUP BY b.id""", i=base_id, o=owner)
        if not rows:
            raise CapabilityError('knowledge base not found')
        with self.ledger._tx() as con:
            _, ready, chunks = self._base_stats(con, owner).get(base_id, (0, 0, 0))
        return self._row_base(rows[0][:9], rows[0][9], rows[0][10], ready, chunks)

    def update_base(self, owner, base_id, name=None,
                    embedding_connection_id=_KEEP_EMBEDDING,
                    chunk_size=None, chunk_overlap=None):
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run(
                """SELECT chunk_size,chunk_overlap FROM knowledge_bases
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' FOR UPDATE""",
                i=base_id, o=owner)
            if not rows:
                raise CapabilityError('knowledge base not found')
            size, overlap = self._chunk_settings(
                chunk_size if chunk_size is not None else rows[0][0],
                chunk_overlap if chunk_overlap is not None else rows[0][1])
            if name is not None:
                name = str(name).strip()
                if not name or len(name.encode()) > 120:
                    raise CapabilityError('knowledge base name required (<=120 bytes)')
                con.run("UPDATE knowledge_bases SET name=:n WHERE id=:i",
                        n=name, i=base_id)
            if embedding_connection_id is not _KEEP_EMBEDDING:
                self._check_knowledge_embedding(con, owner, embedding_connection_id)
                con.run("""UPDATE knowledge_bases SET embedding_connection_id=:e
                            WHERE id=:i""", e=embedding_connection_id, i=base_id)
            con.run("""UPDATE knowledge_bases SET chunk_size=:s,
                          chunk_overlap=:ov, updated_at=now() WHERE id=:i""",
                    s=size, ov=overlap, i=base_id)
        return self.get_base(owner, base_id)

    def delete_base(self, owner, base_id):
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run(
                """SELECT 1 FROM knowledge_bases
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' FOR UPDATE""",
                i=base_id, o=owner)
            if not rows:
                raise CapabilityError('knowledge base not found')
            remaining = con.run(
                """SELECT count(*) FROM knowledge_documents
                    WHERE base_id=:i AND state!='DELETED'""", i=base_id)[0][0]
            if int(remaining):
                raise CapabilityError('knowledge base still has documents')
            con.run("""UPDATE knowledge_bases SET state='DELETED',updated_at=now()
                        WHERE id=:i""", i=base_id)
        return True

    def _base_settings(self, con, owner, base_id):
        rows = con.run(
            """SELECT chunk_size,chunk_overlap,embedding_connection_id,
                      application_id
                 FROM knowledge_bases
                WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
            i=base_id, o=owner)
        if not rows:
            raise CapabilityError('knowledge base not found')
        return rows[0]

    def create_document_upload(self, owner, base_id, name, mime, raw, object_key,
                               embedding_connection_id=_KEEP_EMBEDDING):
        from . import knowledge_parse
        parsed = knowledge_parse.parse_upload(
            name, mime, raw,
            max_bytes=self._limit('knowledge_upload_max_bytes'),
            max_text_chars=self._limit('knowledge_parse_max_chars'))
        title = str(name or '').strip()[:160]
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            (size_cfg, overlap_cfg, base_embedding,
             base_application) = self._base_settings(con, owner, base_id)
            embedding = (base_embedding if embedding_connection_id is _KEEP_EMBEDDING
                         else embedding_connection_id)
            self._check_knowledge_embedding(con, owner, embedding)
            stats = con.run(
                """SELECT COUNT(*),COALESCE(SUM(bytes),0) FROM knowledge_documents
                    WHERE base_id=:b AND state!='DELETED'""", b=base_id)[0]
            if int(stats[0]) >= self._limit('knowledge_docs_per_base'):
                raise CapabilityError('knowledge base document quota exceeded')
            if int(stats[1]) + len(raw) > self._limit('knowledge_base_max_bytes'):
                raise CapabilityError('knowledge base size quota exceeded')
            did, vid = _id(), _id()
            con.run(
                """INSERT INTO knowledge_documents(
                       tenant_id,id,owner_id,application_id,title,content,base_id,
                       source_type,original_name,mime,bytes,object_key)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:a,:t,:c,:b,:st,:on,:m,:n,:k)""",
                i=did, o=owner, a=base_application, t=title,
                c=parsed['text'], b=base_id,
                st=parsed['source_type'], on=str(name)[:200], m=str(mime or ''),
                n=len(raw), k=object_key)
            con.run(
                """INSERT INTO knowledge_versions(
                       tenant_id,id,document_id,seq,content,content_sha256,
                       embedding_connection_id,parser,chunk_size,chunk_overlap,
                       original_name,mime,bytes,object_key)
                   VALUES(current_setting('app.tenant_id'),:v,:d,1,:c,:h,:e,:p,:s,:ov,:on,:m,:n,:k)""",
                v=vid, d=did, c=parsed['text'], h=_sha(parsed['text']),
                e=embedding, p=parsed['parser'], s=size_cfg, ov=overlap_cfg,
                on=str(name)[:200], m=str(mime or ''), n=len(raw), k=object_key)
            self._enqueue_knowledge_ingest(owner, version_id=vid,
                                           connection=con)
            result = {'id': did, 'version_id': vid, 'base_id': base_id,
                      'title': title, 'seq': 1, 'parser': parsed['parser'],
                      'chars': len(parsed['text']), 'bytes': len(raw)}
        return result

    def update_document_upload(self, owner, document_id, name, mime, raw,
                               object_key, expected_revision=None):
        from . import knowledge_parse
        parsed = knowledge_parse.parse_upload(
            name, mime, raw,
            max_bytes=self._limit('knowledge_upload_max_bytes'),
            max_text_chars=self._limit('knowledge_parse_max_chars'))
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            rows = con.run(
                """SELECT d.revision,d.base_id,b.chunk_size,b.chunk_overlap,
                          b.embedding_connection_id
                     FROM knowledge_documents d
                     JOIN knowledge_bases b ON b.id=d.base_id
                    WHERE d.id=:i AND d.owner_id=:o AND d.state='ACTIVE'
                    FOR UPDATE OF d""", i=document_id, o=owner)
            if not rows:
                raise CapabilityError('document not found')
            revision, base_id, chunk_size, chunk_overlap, embedding = rows[0]
            if expected_revision is not None and int(expected_revision) != int(revision):
                raise CapabilityError('document revision conflict')
            self._check_knowledge_embedding(con, owner, embedding)
            stats = con.run(
                """SELECT COALESCE(SUM(bytes),0) FROM knowledge_documents
                    WHERE base_id=:b AND state!='DELETED' AND id<>:d""",
                b=base_id, d=document_id)[0][0]
            current = con.run(
                """SELECT bytes FROM knowledge_documents WHERE id=:d""",
                d=document_id)[0][0] or 0
            if int(stats) + len(raw) > self._limit('knowledge_base_max_bytes'):
                raise CapabilityError('knowledge base size quota exceeded')
            seq = con.run(
                """SELECT COALESCE(MAX(seq),0)+1 FROM knowledge_versions
                    WHERE document_id=:d""", d=document_id)[0][0]
            if int(seq) > self._limit('knowledge_versions_per_document_max'):
                raise CapabilityError('knowledge version quota exceeded')
            vid = _id()
            con.run(
                """INSERT INTO knowledge_versions(
                       tenant_id,id,document_id,seq,content,content_sha256,
                       embedding_connection_id,parser,chunk_size,chunk_overlap,
                       original_name,mime,bytes,object_key)
                   VALUES(current_setting('app.tenant_id'),:v,:d,:n,:c,:h,:e,:p,:s,:ov,:on,:m,:b,:k)""",
                v=vid, d=document_id, n=seq, c=parsed['text'],
                h=_sha(parsed['text']), e=embedding, p=parsed['parser'],
                s=chunk_size, ov=chunk_overlap, on=str(name)[:200],
                m=str(mime or ''), b=len(raw), k=object_key)
            con.run(
                """UPDATE knowledge_documents
                      SET title=:t,content=:c,revision=revision+1,
                          source_type=:st,original_name=:on,mime=:m,bytes=:b,
                          object_key=:k,updated_at=now()
                    WHERE id=:d""",
                t=str(name or '')[:160], c=parsed['text'],
                st=parsed['source_type'], on=str(name)[:200],
                m=str(mime or ''), b=len(raw), k=object_key, d=document_id)
            self._enqueue_knowledge_ingest(owner, version_id=vid,
                                           connection=con)
            result = {'id': document_id, 'version_id': vid, 'seq': seq,
                      'parser': parsed['parser'], 'chars': len(parsed['text']),
                      'bytes': len(raw)}
        return result

    def document_detail(self, owner, document_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT d.id,d.title,d.application_id,d.revision,d.state,
                          d.base_id,b.name,d.source_type,d.original_name,d.mime,
                          d.bytes,d.updated_at
                     FROM knowledge_documents d
                     LEFT JOIN knowledge_bases b ON b.id=d.base_id
                    WHERE d.id=:i AND d.owner_id=:o AND d.state!='DELETED'""",
                i=document_id, o=owner)
            if not rows:
                raise CapabilityError('document not found')
            r = rows[0]
            doc = {'id': r[0], 'title': r[1], 'application_id': r[2],
                   'revision': r[3], 'state': r[4], 'base_id': r[5],
                   'base_name': r[6], 'source_type': r[7], 'original_name': r[8],
                   'mime': r[9], 'bytes': r[10], 'updated_at': r[11]}
            versions = con.run(
                """SELECT v.id,v.seq,v.parser,v.chunk_size,v.chunk_overlap,
                          v.bytes,v.state,v.created_at,v.original_name,
                          i.state,i.chunk_count,i.error,i.truncated,
                          i.omitted_chunks
                     FROM knowledge_versions v
                     LEFT JOIN knowledge_ingestions i ON i.version_id=v.id
                    WHERE v.document_id=:d ORDER BY v.seq DESC""",
                d=document_id)
            doc['versions'] = [
                {'id': v[0], 'seq': v[1], 'parser': v[2], 'chunk_size': v[3],
                 'chunk_overlap': v[4], 'bytes': v[5], 'state': v[6],
                 'created_at': v[7], 'original_name': v[8],
                 'ingestion_state': v[9], 'chunk_count': v[10],
                 'error': v[11], 'truncated': v[12],
                 'omitted_chunks': v[13]} for v in versions]
        return doc

    def document_chunks(self, owner, document_id, version_id=None, limit=100):
        with self.ledger._tx() as con:
            doc = con.run(
                """SELECT 1 FROM knowledge_documents
                    WHERE id=:i AND owner_id=:o AND state!='DELETED'""",
                i=document_id, o=owner)
            if not doc:
                raise CapabilityError('document not found')
            if version_id is None:
                rows = con.run(
                    """SELECT id FROM knowledge_versions
                        WHERE document_id=:d AND state='ACTIVE'
                        ORDER BY seq DESC LIMIT 1""", d=document_id)
                if not rows:
                    return []
                version_id = rows[0][0]
            else:
                owned = con.run(
                    """SELECT 1 FROM knowledge_versions
                        WHERE id=:v AND document_id=:d""",
                    v=version_id, d=document_id)
                if not owned:
                    raise CapabilityError('version not found')
            chunks = con.run(
                """SELECT seq,text,sha256,start_offset,end_offset
                     FROM knowledge_chunks WHERE version_id=:v
                    ORDER BY seq LIMIT :l""", v=version_id, l=int(limit))
        return {'version_id': version_id,
                'items': [{'seq': c[0], 'text': c[1], 'sha256': c[2],
                           'start_offset': c[3], 'end_offset': c[4]}
                          for c in chunks]}

    def search_debug(self, owner, query, version_ids=None, base_ids=None,
                     limit=5):
        if not str(query or '').strip():
            raise CapabilityError('query required')
        ids = []
        with self.ledger._tx() as con:
            if version_ids:
                rows = con.run(
                    """SELECT v.id FROM knowledge_versions v
                        JOIN knowledge_documents d ON d.id=v.document_id
                       WHERE d.owner_id=:o AND v.state='ACTIVE'
                         AND d.state!='DELETED' AND v.id = ANY(:ids)""",
                    o=owner, ids=list(version_ids))
                ids = [r[0] for r in rows]
            elif base_ids:
                rows = con.run(
                    """SELECT DISTINCT ON (v.document_id) v.id
                         FROM knowledge_versions v
                         JOIN knowledge_documents d ON d.id=v.document_id
                        WHERE d.owner_id=:o AND d.state!='DELETED'
                          AND v.state='ACTIVE' AND d.base_id = ANY(:bases)
                        ORDER BY v.document_id, v.seq DESC""",
                    o=owner, bases=list(base_ids))
                ids = [r[0] for r in rows]
        if not ids:
            return []
        return self.search_knowledge(owner, ids, query)[:int(limit)]

    def list_documents(self, owner, base_id=None):
        sql = """SELECT d.id,d.title,d.application_id,d.end_user_id,
                        d.revision,d.state,d.updated_at,d.base_id,b.name,
                        d.source_type,d.original_name,d.bytes,
                        ing.state,ing.chunk_count,ing.error,
                        latest.id,latest.seq,ing.total_chunks,ing.progress_chunks
                   FROM knowledge_documents d
                   LEFT JOIN knowledge_bases b ON b.id=d.base_id
                   LEFT JOIN LATERAL (
                       SELECT v.id,v.seq FROM knowledge_versions v
                        WHERE v.document_id=d.id AND v.state='ACTIVE'
                        ORDER BY v.seq DESC LIMIT 1) latest ON TRUE
                   LEFT JOIN LATERAL (
                       SELECT i.state,i.chunk_count,i.error,i.total_chunks,i.progress_chunks
                         FROM knowledge_ingestions i
                        WHERE i.version_id=latest.id) ing ON TRUE
                  WHERE d.owner_id=:o AND d.state!='DELETED'"""
        if base_id:
            sql += " AND d.base_id=:b"
        sql += " ORDER BY d.updated_at DESC"
        with self.ledger._tx() as con:
            rows = con.run(sql, o=owner, **({"b": base_id} if base_id else {}))
        return [{'id': r[0], 'title': r[1], 'application_id': r[2],
                 'end_user_id': r[3], 'revision': r[4], 'state': r[5],
                 'updated_at': r[6], 'base_id': r[7], 'base_name': r[8],
                 'source_type': r[9], 'original_name': r[10], 'bytes': r[11],
                 'ingestion_state': r[12], 'chunk_count': r[13],
                 'ingestion_error': r[14], 'version_id': r[15],
                 'version_seq': r[16], 'ingestion_total_chunks': r[17],
                 'ingestion_progress_chunks': r[18]}
                for r in rows]

    def document_source(self, owner, document_id, version_id=None):
        with self.ledger._tx() as con:
            if version_id:
                rows = con.run(
                    """SELECT v.object_key,v.original_name,v.mime,v.bytes,v.seq
                         FROM knowledge_versions v
                         JOIN knowledge_documents d ON d.id=v.document_id
                        WHERE v.id=:v AND v.document_id=:d AND d.owner_id=:o""",
                    v=version_id, d=document_id, o=owner)
            else:
                rows = con.run(
                    """SELECT v.object_key,v.original_name,v.mime,v.bytes,v.seq
                         FROM knowledge_versions v
                         JOIN knowledge_documents d ON d.id=v.document_id
                        WHERE v.document_id=:d AND d.owner_id=:o
                        ORDER BY v.seq DESC LIMIT 1""",
                    d=document_id, o=owner)
        if not rows or not rows[0][0]:
            raise CapabilityError('source file not available')
        r = rows[0]
        return {'object_key': r[0], 'name': r[1] or 'document.bin',
                'mime': r[2] or 'application/octet-stream',
                'bytes': int(r[3] or 0), 'seq': r[4]}

    def update_document(self, owner, document_id, content, expected_revision,
                        embedding_connection_id=_KEEP_EMBEDDING):
        if not isinstance(content, str) or not content.strip():
            raise CapabilityError('document content required')
        if len(content.encode()) > self._limit('knowledge_document_content_max_bytes'):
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
            if int(seq) > self._limit('knowledge_versions_per_document_max'):
                raise CapabilityError('knowledge version quota exceeded')
            settings = con.run("""SELECT b.chunk_size,b.chunk_overlap
                                      FROM knowledge_documents d
                                      JOIN knowledge_bases b ON b.id=d.base_id
                                     WHERE d.id=:d""", d=document_id)
            chunk_size, chunk_overlap = ((settings[0][0], settings[0][1])
                                         if settings else (800, 100))
            vid = _id()
            con.run("""INSERT INTO knowledge_versions(tenant_id,id,document_id,seq,content,
                       content_sha256,embedding_connection_id,parser,chunk_size,
                       chunk_overlap) VALUES(current_setting('app.tenant_id'),:v,:d,:n,:c,:h,:e,'text',:s,:o2)""",
                    v=vid, d=document_id, n=seq, c=content, h=_sha(content),
                    e=embedding_connection_id, s=chunk_size, o2=chunk_overlap)
            con.run("""UPDATE knowledge_documents SET bytes=:n WHERE id=:d""",
                    n=len(content.encode()), d=document_id)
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
                            AND deployment_id IS NOT DISTINCT FROM CAST(:d AS TEXT)
                            AND project_id IS NOT DISTINCT FROM CAST(:p AS TEXT)
                            AND COALESCE(session_id,'')=COALESCE(:s,'')
                            AND scope=:sc AND key=:k""" +
                       (" FOR UPDATE" if for_update else ""),
                       o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                       u=scope_ctx.get('end_user_id'),
                       g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'),
                       d=scope_ctx.get('deployment_id'), p=scope_ctx.get('project_id'),
                       s=session_id, sc=scope, k=key)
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
                                AND deployment_id IS NOT DISTINCT FROM CAST(:d AS TEXT)
                                AND project_id IS NOT DISTINCT FROM CAST(:p AS TEXT)
                                AND COALESCE(session_id,'')=COALESCE(:s,'')
                                AND scope=:sc AND state='ACTIVE'
                              ORDER BY key""",
                           o=scope_ctx['owner_id'], a=scope_ctx.get('application_id'),
                           u=scope_ctx.get('end_user_id'),
                           g=scope_ctx['agent_id'], m=scope_ctx.get('memory_instance_id'),
                           d=scope_ctx.get('deployment_id'), p=scope_ctx.get('project_id'),
                           s=session_id, sc=scope)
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
        value_limit = self._limit('memory_value_max_bytes')
        if not isinstance(value, str) or len(value.encode()) > value_limit:
            raise CapabilityError('memory value too large (<=%d bytes)' % value_limit)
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
                if int(count) >= self._limit('memory_keys_max'):
                    raise CapabilityError('memory key quota exceeded')
                item_id = _id()
                con.run("""INSERT INTO memory_items(tenant_id,id,owner_id,application_id,
                           end_user_id,agent_id,session_id,scope,key,value,memory_instance_id,
                           deployment_id,project_id,
                           revision,state,provenance,content_sha256,index_state)
                           VALUES(current_setting('app.tenant_id'),:i,:o,:a,:u,:g,:s,:sc,:k,:v,:m,:d,:pj,1,'ACTIVE',
                                  (:p)::jsonb,:h,'PENDING')""",
                        i=item_id, o=scope_ctx['owner_id'],
                        a=scope_ctx.get('application_id'),
                        u=scope_ctx.get('end_user_id'), g=scope_ctx['agent_id'],
                        m=scope_ctx.get('memory_instance_id'),
                        d=scope_ctx.get('deployment_id'), pj=scope_ctx.get('project_id'),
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

    def purge_end_user(self, owner, instance_id, end_user_id,
                       deployment_id=None):
        """Delete one final user's memory inside an instance (data subject request)."""
        end_user_id = str(end_user_id or '').strip()
        if not end_user_id or len(end_user_id.encode()) > 200:
            raise CapabilityError('end_user_id required (<=200 bytes)')
        from .lifecycle import lock_owner
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT 1 FROM memory_instances
                    WHERE id=:i AND owner_id=:o AND state!='DELETED'""",
                i=instance_id, o=owner)
            if not rows:
                raise CapabilityError('memory instance not found')
            clauses = ["owner_id=:o", "memory_instance_id=:i",
                       "end_user_id=:u", "state!='DELETED'"]
            params = {"o": owner, "i": instance_id, "u": end_user_id}
            if deployment_id:
                clauses.append("deployment_id=:d")
                params["d"] = deployment_id
            where = " AND ".join(clauses)
            facts = con.run(
                "SELECT id,revision FROM memory_facts WHERE " + where +
                " FOR UPDATE", **params)
            items = con.run(
                "SELECT id,revision FROM memory_items WHERE " + where +
                " FOR UPDATE", **params)
            for fact_id, revision in facts:
                con.run(
                    """UPDATE memory_facts SET state='DELETED',text='',
                           revision=revision+1,index_state='PENDING',updated_at=now()
                         WHERE id=:i""", i=fact_id)
                self._enqueue_memory_index(
                    con, owner, 'fact', fact_id, 'delete', int(revision) + 1)
            for item_id, revision in items:
                con.run(
                    """UPDATE memory_items SET state='DELETED',value='',
                           revision=revision+1,index_state='PENDING',updated_at=now()
                         WHERE id=:i""", i=item_id)
                self._enqueue_memory_index(
                    con, owner, 'item', item_id, 'delete', int(revision) + 1)
            con.run("""UPDATE memory_fact_changes SET state='REJECTED'
                        WHERE owner_id=:o AND state='PENDING'
                          AND fact_id = ANY(CAST(:ids AS text[]))""",
                    o=owner, ids=[r[0] for r in facts])
        return {'end_user_id': end_user_id, 'deployment_id': deployment_id,
                'facts': len(facts), 'items': len(items)}

    def expire_retained(self, limit=500):
        """Expire memory older than the effective instance/service retention."""
        expired = {'facts': 0, 'items': 0}
        with self.ledger._tx() as con:
            facts = con.run(
                """SELECT f.id,f.owner_id,f.revision
                     FROM memory_facts f
                     JOIN memory_instances m ON m.id=f.memory_instance_id
                     LEFT JOIN agent_deployments d ON d.id=f.deployment_id
                     LEFT JOIN agent_service_revisions r ON r.id=(
                       SELECT id FROM agent_service_revisions
                        WHERE deployment_id=d.id ORDER BY generation DESC LIMIT 1)
                    WHERE f.state IN ('ACTIVE','CANDIDATE')
                      AND COALESCE((r.memory_policy->>'retention_days')::int,
                                   m.retention_days, 0) > 0
                      AND f.updated_at < now() -
                          (COALESCE((r.memory_policy->>'retention_days')::int,
                                    m.retention_days) || ' days')::interval
                    LIMIT :n FOR UPDATE OF f""", n=limit)
            items = con.run(
                """SELECT i.id,i.owner_id,i.revision
                     FROM memory_items i
                     JOIN memory_instances m ON m.id=i.memory_instance_id
                     LEFT JOIN agent_deployments d ON d.id=i.deployment_id
                     LEFT JOIN agent_service_revisions r ON r.id=(
                       SELECT id FROM agent_service_revisions
                        WHERE deployment_id=d.id ORDER BY generation DESC LIMIT 1)
                    WHERE i.state='ACTIVE'
                      AND COALESCE((r.memory_policy->>'retention_days')::int,
                                   m.retention_days, 0) > 0
                      AND i.updated_at < now() -
                          (COALESCE((r.memory_policy->>'retention_days')::int,
                                    m.retention_days) || ' days')::interval
                    LIMIT :n FOR UPDATE OF i""", n=limit)
            for fact_id, owner, revision in facts:
                con.run(
                    """UPDATE memory_facts SET state='DELETED',text='',
                           revision=revision+1,index_state='PENDING',updated_at=now()
                         WHERE id=:i""", i=fact_id)
                self._enqueue_memory_index(
                    con, owner, 'fact', fact_id, 'delete', int(revision) + 1)
            for item_id, owner, revision in items:
                con.run(
                    """UPDATE memory_items SET state='DELETED',value='',
                           revision=revision+1,index_state='PENDING',updated_at=now()
                         WHERE id=:i""", i=item_id)
                self._enqueue_memory_index(
                    con, owner, 'item', item_id, 'delete', int(revision) + 1)
        expired['facts'] = len(facts)
        expired['items'] = len(items)
        return expired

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
            for field in ("deployment_id", "project_id"):
                if scope_ctx.get(field):
                    clauses.append(field + "=:" + field)
                    params[field] = scope_ctx[field]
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
                for field in ("application_id", "end_user_id",
                              "deployment_id", "project_id"):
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
                          session_id=None, memory_instance_id=None,
                          limit=200):
        """Management view: metadata only, values are revealed separately."""
        clauses = ["owner_id=:o", "state='ACTIVE'"]
        params = {'o': owner, 'n': min(int(limit), 500)}
        for name, value in (
                ('agent_id', agent_id), ('scope', scope),
                ('application_id', application_id),
                ('end_user_id', end_user_id), ('session_id', session_id),
                ('memory_instance_id', memory_instance_id)):
            if value is not None:
                clauses.append('%s=:%s' % (name, name))
                params[name] = value
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,application_id,end_user_id,session_id,
                          scope,key,revision,index_state,updated_at,
                          memory_instance_id
                     FROM memory_items WHERE """ + " AND ".join(clauses) +
                " ORDER BY updated_at DESC LIMIT :n", **params)
            return [{'id': r[0], 'agent_id': r[1], 'application_id': r[2],
                     'end_user_id': r[3], 'session_id': r[4], 'scope': r[5],
                     'key': r[6], 'revision': r[7], 'index_state': r[8],
                     'updated_at': r[9], 'memory_instance_id': r[10]}
                    for r in rows]

    def memory_item_reveal(self, owner, item_id, actor='owner'):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT key,value,scope,revision FROM memory_items
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
                i=item_id, o=owner)
            if not rows:
                return None
            con.run("""INSERT INTO memory_events(tenant_id,owner_id,item_id,action,actor,detail)
                       VALUES(current_setting('app.tenant_id'),:o,:i,'reveal',:a,'{}'::jsonb)""",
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
            con.run("""INSERT INTO memory_events(tenant_id,owner_id,fact_id,action,actor,detail)
                       VALUES(current_setting('app.tenant_id'),:o,:f,'reveal',:a,'{}'::jsonb)""",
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
            con.run("""INSERT INTO memory_events(tenant_id,owner_id,fact_id,action,actor,detail)
                       VALUES(current_setting('app.tenant_id'),:o,:f,:a,:u,(:d)::jsonb)""",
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
            con.run("""INSERT INTO memory_events(tenant_id,owner_id,fact_id,action,actor,detail)
                       VALUES(current_setting('app.tenant_id'),:o,:f,:a,:u,(:d)::jsonb)""",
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

    # -------------------------------------------------------- external MCP
    @staticmethod
    def _mcp_name(name):
        name = str(name or '').strip().lower()
        if not re.match(r'^[a-z0-9][a-z0-9-]{1,40}$', name):
            raise CapabilityError('MCP server name must be 2-41 chars of a-z0-9-')
        return name

    def _mcp_row(self, con, owner, server_id):
        rows = con.run(
            """SELECT id,owner_id,name,url,transport,auth_ciphertext,
                      timeout_seconds,state,tools,catalog_sha256,last_error,
                      last_refreshed_at,created_at,scope
                 FROM mcp_servers WHERE id=:i AND (owner_id=:o OR scope='builtin')""",
            i=server_id, o=owner)
        if not rows:
            raise CapabilityError('MCP server not found')
        r = rows[0]
        return {'id': r[0], 'owner_id': r[1], 'name': r[2], 'url': r[3],
                'transport': r[4], 'auth_ciphertext': r[5],
                'timeout_seconds': int(r[6]), 'state': r[7],
                'tools': r[8] or [], 'catalog_sha256': r[9],
                'last_error': r[10], 'last_refreshed_at': r[11],
                'created_at': r[12], 'scope': r[13]}

    @staticmethod
    def _mcp_public(row):
        return {key: row[key] for key in (
            'id', 'name', 'url', 'transport', 'scope', 'timeout_seconds',
            'state', 'tools', 'catalog_sha256', 'last_error',
            'last_refreshed_at', 'created_at')} | {
            'has_auth': bool(row.get('auth_ciphertext'))}

    @staticmethod
    def _mcp_headers(row):
        from . import model_gateway
        if not row.get('auth_ciphertext'):
            return {}
        try:
            return json.loads(model_gateway._decrypt(row['auth_ciphertext']) or '{}')
        except Exception:
            raise CapabilityError('MCP credential cannot be decrypted')

    def create_mcp_server(self, owner, name, url, headers=None,
                          timeout_seconds=None):
        if not config.MCP_EXTERNAL_ENABLED:
            raise CapabilityError('external MCP is disabled on this deployment')
        from . import mcp_external, model_gateway
        name = self._mcp_name(name)
        try:
            url = mcp_external.validate_url(url)
        except mcp_external.MCPExternalError as exc:
            raise CapabilityError(str(exc)) from None
        headers = headers or {}
        header_limit = self._limit('mcp_headers_max')
        if not isinstance(headers, dict) or len(headers) > header_limit:
            raise CapabilityError('MCP auth headers must be an object (<=%d)' % header_limit)
        for key, value in headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CapabilityError('MCP auth headers must be strings')
        timeout = max(3, min(60, int(timeout_seconds or self._limit('mcp_timeout_seconds'))))
        ciphertext = (model_gateway._encrypt(json.dumps(
            headers, sort_keys=True)) if headers else None)
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            duplicate = con.run(
                "SELECT 1 FROM mcp_servers WHERE owner_id=:o AND name=:n",
                o=owner, n=name)
            if duplicate:
                raise CapabilityError('MCP server with this name already exists')
            server_id = _id()
            con.run(
                """INSERT INTO mcp_servers(id,owner_id,tenant_id,name,url,
                       transport,auth_ciphertext,timeout_seconds)
                   VALUES(:i,:o,:t,:n,:u,'http',:a,:to)""",
                i=server_id, o=owner, t=_effective_tenant(), n=name, u=url,
                a=ciphertext, to=timeout)
            row = self._mcp_row(con, owner, server_id)
        return self._mcp_public(row)

    def update_mcp_server(self, owner, server_id, name=None, url=None,
                          headers=None, timeout_seconds=None):
        from . import mcp_external, model_gateway
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            row = self._mcp_row(con, owner, server_id)
            updates = []
            params = {"i": server_id}
            if name is not None:
                params["n"] = self._mcp_name(name)
                updates.append("name=:n")
            if url is not None:
                try:
                    params["u"] = mcp_external.validate_url(url)
                except mcp_external.MCPExternalError as exc:
                    raise CapabilityError(str(exc)) from None
                updates.append("url=:u")
            if headers is not None:
                header_limit = self._limit('mcp_headers_max')
                if not isinstance(headers, dict) or len(headers) > header_limit:
                    raise CapabilityError('MCP auth headers must be an object (<=%d)' % header_limit)
                for key, value in headers.items():
                    if not isinstance(key, str) or not isinstance(value, str):
                        raise CapabilityError('MCP auth headers must be strings')
                params["a"] = (model_gateway._encrypt(json.dumps(
                    headers, sort_keys=True)) if headers else None)
                updates.append("auth_ciphertext=:a")
            if timeout_seconds is not None:
                params["to"] = max(3, min(60, int(timeout_seconds)))
                updates.append("timeout_seconds=:to")
            if updates:
                con.run("UPDATE mcp_servers SET %s,updated_at=now() "
                        "WHERE id=:i" % ", ".join(updates), **params)
            if url is not None or headers is not None:
                con.run("UPDATE mcp_servers SET tools='[]'::jsonb,catalog_sha256=NULL WHERE id=:i",i=server_id)
                if config.MCP_TOOL_PROJECTION:
                    con.run("UPDATE tools SET state='OFFLINE' WHERE source='mcp' AND source_ref=:i AND owner_id=:o",i=server_id,o=owner)
            synced = self._mcp_row(con, owner, server_id)
        return self._mcp_public(synced)

    def list_mcp_servers(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,name,url,transport,auth_ciphertext,
                          timeout_seconds,state,tools,catalog_sha256,last_error,
                          last_refreshed_at,created_at,scope
                     FROM mcp_servers
                    WHERE (owner_id=:o OR scope='builtin') AND state!='DELETED'
                    ORDER BY created_at DESC""", o=owner)
        out = []
        for r in rows:
            out.append(self._mcp_public({
                'id': r[0], 'owner_id': r[1], 'name': r[2], 'url': r[3],
                'transport': r[4], 'auth_ciphertext': r[5],
                'timeout_seconds': int(r[6]), 'state': r[7],
                'tools': r[8] or [], 'catalog_sha256': r[9],
                'last_error': r[10], 'last_refreshed_at': r[11],
                'created_at': r[12], 'scope': r[13]}))
        return out

    def get_mcp_server(self, owner, server_id):
        with self.ledger._tx() as con:
            return self._mcp_public(self._mcp_row(con, owner, server_id))

    def refresh_mcp_server(self, owner, server_id):
        from . import mcp_external
        with self.ledger._tx() as con:
            row = self._mcp_row(con, owner, server_id)
        if row['state'] != 'ACTIVE':
            raise CapabilityError('MCP server is not active')
        if row.get('scope') == 'builtin' or row.get('transport') == 'builtin':
            return self._mcp_public(row)
        try:
            tools = mcp_external.fetch_catalog(
                row['url'], self._mcp_headers(row), row['timeout_seconds'])
            digest = _sha(json.dumps(tools, sort_keys=True,
                                     separators=(',', ':')))
        except mcp_external.MCPExternalError as exc:
            with self.ledger._tx() as con:
                con.run("""UPDATE mcp_servers SET last_error=:e,updated_at=now()
                            WHERE id=:i""", e=str(exc)[:500], i=server_id)
            raise CapabilityError(str(exc)) from None
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            current = self._mcp_row(con, owner, server_id)
            if current['state'] != 'ACTIVE' or any(current[k] != row[k] for k in ('url','auth_ciphertext','timeout_seconds','catalog_sha256')):
                raise CapabilityError('MCP server changed during refresh; retry')
            con.run("""UPDATE mcp_servers SET tools=(:t)::jsonb,
                          catalog_sha256=:h,last_error=NULL,
                          last_refreshed_at=now(),updated_at=now()
                        WHERE id=:i""",
                    t=json.dumps(tools), h=digest, i=server_id)
            row = self._mcp_row(con, owner, server_id)
            if config.MCP_TOOL_PROJECTION:
                from . import mcp_projection
                mcp_projection.sync(con, owner, row)
        return self._mcp_public(row)

    def set_mcp_server_state(self, owner, server_id, action):
        if action not in ('offline', 'restore', 'delete'):
            raise CapabilityError('action must be offline, restore or delete')
        with self.ledger._tx() as con:
            current = self._mcp_row(con, owner, server_id)
            if current.get('scope') == 'builtin':
                raise CapabilityError('平台内置 MCP 由平台维护')
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            row = self._mcp_row(con, owner, server_id)
            if action == 'delete':
                if row['state'] != 'OFFLINE':
                    raise CapabilityError('MCP server must be offline before delete')
                used = con.run(
                    """SELECT 1 FROM agent_drafts
                        WHERE owner_id=:o AND capabilities->'mcp_external' @> (:j)::jsonb
                       UNION ALL
                       SELECT 1 FROM agent_versions
                        WHERE owner_id=:o AND capabilities->'mcp_external' @> (:j)::jsonb
                       LIMIT 1""",
                    o=owner, j=json.dumps([{'server_id': server_id}]))
                if used:
                    raise CapabilityError('MCP server is still bound by an agent')
            target = {'offline': 'OFFLINE', 'restore': 'ACTIVE',
                      'delete': 'DELETED'}[action]
            con.run("""UPDATE mcp_servers SET state=:s,updated_at=now()
                        WHERE id=:i AND owner_id=:o""",
                    s=target, i=server_id, o=owner)
        return self.get_mcp_server(owner, server_id)

    def mcp_external_call(self, owner, server_id, tool, arguments,
                          *, turn_id=None, job_id=None, call_key=None, binding=None):
        from . import mcp_external, mcp as platform_mcp
        if not isinstance(arguments, dict):
            raise CapabilityError('MCP arguments must be an object')
        with self.ledger._tx() as con:
            row = self._mcp_row(con, owner, server_id)
        if row['state'] not in ('ACTIVE', 'OFFLINE'):
            raise CapabilityError('MCP server is not active')
        if (row.get('transport') != 'builtin'
                and not config.MCP_EXTERNAL_ENABLED):
            raise CapabilityError('external MCP is disabled at runtime')
        from . import mcp_projection
        with self.ledger._tx() as con:
            try:
                mcp_projection.validate(con, owner, row, binding or {})
                projection_id = mcp_projection.remote_version_id(con,owner,binding or {'server_id':server_id},tool)
            except ValueError as exc:
                raise CapabilityError(str(exc)) from None
        names = {item.get('name') for item in row['tools'] or []}
        if tool not in names:
            raise CapabilityError('MCP tool is not in the approved catalog')
        args_sha = _sha(json.dumps(arguments, sort_keys=True,
                                   separators=(',', ':')))
        call_key = str(call_key or ('auto:%s:%s:%s' % (
            turn_id or '-', tool, args_sha)))
        call_id = _id()
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con,owner)
            row = self._mcp_row(con,owner,server_id)
            if row['state'] not in ('ACTIVE','OFFLINE'):
                raise CapabilityError('MCP server is not active')
            try:
                mcp_projection.validate(con,owner,row,binding or {})
                projection_id = mcp_projection.remote_version_id(con,owner,binding or {'server_id':server_id},tool)
            except ValueError as exc:
                raise CapabilityError(str(exc)) from None
            if tool not in {item.get('name') for item in row['tools'] or []}:
                raise CapabilityError('MCP tool is not in the approved catalog')
            existing = con.run(
                """SELECT id,state,result,owner_id,server_id,tool,args_sha256 FROM external_mcp_calls
                    WHERE tenant_id=:t AND call_key=:k""",
                t=_effective_tenant(), k=call_key)
            if existing:
                if tuple(existing[0][3:]) != (owner,server_id,tool,args_sha):
                    raise CapabilityError('MCP invocation key already belongs to different arguments or scope')
                state, result = existing[0][1], existing[0][2]
                if state == 'SUCCEEDED':
                    return {'server_id': server_id, 'server': row['name'],
                            'tool': tool, 'result': result,
                            'call_id': existing[0][0], 'cached': True, 'tool_version_id':projection_id}
                raise CapabilityError(
                    'external MCP call already started; outcome may be unknown')
            if turn_id:
                count = con.run(
                    """SELECT (SELECT count(*) FROM mcp_calls WHERE turn_id=:t)
                            + (SELECT count(*) FROM external_mcp_calls
                                WHERE turn_id=:t)""", t=turn_id)[0][0]
                if int(count) >= self._limit('mcp_calls_per_turn_max'):
                    raise CapabilityError('MCP call quota exceeded')
            inserted = con.run(
                """INSERT INTO external_mcp_calls(
                       id,owner_id,tenant_id,server_id,tool,args_sha256,
                       turn_id,job_id,call_key,state,tool_version_id)
                   VALUES(:i,:o,:t,:s,:tool,:h,:turn,:job,:k,'STARTED',:projection)
                   ON CONFLICT (tenant_id,call_key) WHERE call_key IS NOT NULL
                   DO NOTHING RETURNING id""",
                i=call_id, o=owner, t=_effective_tenant(), s=server_id,
                tool=tool, h=args_sha, turn=turn_id, job=job_id, k=call_key, projection=projection_id)
            if not inserted:
                raise CapabilityError(
                    'external MCP call already started; outcome may be unknown')
        try:
            if row.get('transport') == 'builtin':
                result = platform_mcp.call(tool, arguments)
            else:
                result = mcp_external.call_tool(
                    row['url'], self._mcp_headers(row), tool, arguments,
                    row['timeout_seconds'])
        except (mcp_external.MCPExternalError, platform_mcp.MCPError) as exc:
            with self.ledger._tx() as con:
                con.run("""UPDATE external_mcp_calls SET state='UNKNOWN',
                               error=:e,updated_at=now()
                            WHERE id=:i""", e=str(exc)[:500], i=call_id)
            raise CapabilityError(str(exc)) from None
        with self.ledger._tx() as con:
            con.run("""UPDATE external_mcp_calls SET state='SUCCEEDED',
                           result=(:r)::jsonb,updated_at=now()
                        WHERE id=:i""",
                    r=json.dumps(result), i=call_id)
        return {'server_id': server_id, 'server': row['name'], 'tool': tool,
                'result': result, 'call_id': call_id, 'tool_version_id':projection_id}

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
            if int(count) >= self._limit('mcp_calls_per_turn_max'):
                raise CapabilityError('MCP call quota exceeded')
            con.run("""INSERT INTO mcp_calls(tenant_id,id,owner_id,application_id,end_user_id,
                       agent_id,session_id,turn_id,execution_id,service_id,tool,
                       args_sha256,state)
                       VALUES(current_setting('app.tenant_id'),:i,:o,:a,:u,:g,:s,:t,:e,:sv,:tool,:h,'PENDING')""",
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
    def validate_knowledge_bases(self, owner, base_ids):
        if base_ids is None:
            return []
        if not isinstance(base_ids, list):
            raise CapabilityError('knowledge_base_ids must be a list')
        out = []
        for raw in base_ids:
            base_id = str(raw or '').strip()
            if not base_id:
                raise CapabilityError('knowledge base id required')
            if base_id in out:
                continue
            with self.ledger._tx() as con:
                rows = con.run(
                    """SELECT id FROM knowledge_bases
                        WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
                    i=base_id, o=owner)
            if not rows:
                raise CapabilityError('知识库不存在或已下线')
            out.append(base_id)
        base_limit = self._limit('knowledge_bases_max')
        if len(out) > base_limit:
            raise CapabilityError('知识库绑定最多 %d 个' % base_limit)
        return out

    def expand_knowledge_bases(self, owner, base_ids):
        versions = []
        with self.ledger._tx() as con:
            for base_id in base_ids:
                rows = con.run(
                    """SELECT v.id
                         FROM knowledge_versions v
                         JOIN knowledge_documents d ON d.id=v.document_id
                        WHERE d.base_id=:b AND d.owner_id=:o
                          AND d.state='ACTIVE' AND v.state='ACTIVE'
                        ORDER BY d.created_at, v.seq""",
                    b=base_id, o=owner)
                if not rows:
                    raise CapabilityError('知识库还没有可用文档')
                for (vid,) in rows:
                    if vid not in versions:
                        versions.append(vid)
        binding_limit = self._limit('knowledge_bindings_max')
        if len(versions) > binding_limit:
            raise CapabilityError('知识库文档版本超过上限（最多 %d 个）' % binding_limit)
        return versions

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
        skill_limit = self._limit('skill_bindings_max')
        if len(skills) > skill_limit:
            raise CapabilityError('技能版本绑定超过上限（最多 %d 个）' % skill_limit)
        knowledge = []
        for vid in raw.get('knowledge_version_ids') or []:
            version = self.knowledge_version(owner, str(vid))
            if not version or (version['state'] != 'ACTIVE' or version['binding_state'] != 'ACTIVE'):
                raise CapabilityError('knowledge version not found or deleted')
            if version['id'] not in knowledge:
                knowledge.append(version['id'])
        binding_limit = self._limit('knowledge_bindings_max')
        if len(knowledge) > binding_limit:
            raise CapabilityError('知识库文档版本超过上限（最多 %d 个）' % binding_limit)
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
        external_raw = raw.get('mcp_external') or []
        external = []
        if external_raw:
            mcp_limit = self._limit('mcp_servers_max')
            if not isinstance(external_raw, list) or len(external_raw) > mcp_limit:
                raise CapabilityError('外部 MCP 服务绑定最多 %d 个' % mcp_limit)
            seen = set()
            for item in external_raw:
                if not isinstance(item, dict):
                    raise CapabilityError('external MCP binding must be an object')
                server_id = str(item.get('server_id') or '')
                if not server_id or server_id in seen:
                    raise CapabilityError('duplicate or missing MCP server id')
                seen.add(server_id)
                with self.ledger._tx() as con:
                    rows = con.run(
                        """SELECT name,state,tools FROM mcp_servers
                            WHERE id=:i AND (owner_id=:o OR scope='builtin')""",
                        i=server_id, o=owner)
                if not rows or rows[0][1] != 'ACTIVE':
                    raise CapabilityError('external MCP server not active')
                allowed = {tool.get('name') for tool in rows[0][2] or []}
                tools = []
                for tool in item.get('tools') or []:
                    if tool not in allowed:
                        raise CapabilityError('external MCP tool not in catalog')
                    if tool not in tools:
                        tools.append(tool)
                if not tools:
                    raise CapabilityError('select at least one external MCP tool')
                tool_limit = self._limit('mcp_tools_per_server_max')
                if len(tools) > tool_limit:
                    raise CapabilityError('单个外部 MCP 服务最多选择 %d 个工具' % tool_limit)
                binding = {'server_id': server_id, 'name': rows[0][0], 'tools': tools}
                if item.get('catalog_sha256') or item.get('tool_version_ids'):
                    binding.update(catalog_sha256=item.get('catalog_sha256'),tool_version_ids=item.get('tool_version_ids'))
                if config.MCP_TOOL_PROJECTION or binding.get('catalog_sha256') or binding.get('tool_version_ids'):
                    from . import mcp_projection
                    with self.ledger._tx() as con:
                        from .lifecycle import lock_owner
                        lock_owner(con,owner)
                        row = self._mcp_row(con,owner,server_id)
                        if row['state'] != 'ACTIVE':
                            raise CapabilityError('external MCP server not active')
                        try:
                            if config.MCP_TOOL_PROJECTION:
                                binding = mcp_projection.pin(con,owner,row,binding)
                            else:
                                mcp_projection.validate(con,owner,row,binding)
                        except ValueError as exc:
                            raise CapabilityError(str(exc)) from None
                external.append(binding)
        tools_raw = raw.get('tools') or {}
        if not isinstance(tools_raw, dict):
            raise CapabilityError('tool binding must be an object')
        tool_versions = []
        bound_kinds = set()
        bound_tool_names = set()
        for vid in raw.get('tool_version_ids') or []:
            version = self.get_tool_version(owner, str(vid))
            if version['state'] != 'ACTIVE' or version.get('binding_state', 'ACTIVE') != 'ACTIVE':
                raise CapabilityError('tool version is not active')
            if version['id'] not in tool_versions:
                tool_versions.append(version['id'])
            names = set()
            if version['tool_kind'] == 'code':
                tools_raw = {**tools_raw, 'code': True}
                bound_kinds.add('code')
                names = {'code_run'}
            elif version['tool_kind'] == 'browser':
                tools_raw = {**tools_raw, 'browser': True}
                bound_kinds.add('browser')
                names = {'browser_open'}
            elif version.get('sandbox_service_version_id'):
                from . import sandbox_services
                with self.ledger._tx() as con:
                    service_version = sandbox_services.version_by_id(
                        con, version['sandbox_service_version_id'])
                names = set(service_version.get('tools') or [])
            duplicate = bound_tool_names & names
            if duplicate:
                raise CapabilityError(
                    '同一沙箱工具不能重复绑定: ' + ', '.join(sorted(duplicate)))
            bound_tool_names |= names
        for kind, (version_id, _label) in BUILTIN_TOOLS.items():
            if (bool(tools_raw.get(kind)) and kind not in bound_kinds
                    and version_id not in tool_versions):
                tool_versions.append(version_id)
        tool_binding_limit = self._limit('tool_bindings_max')
        if len(tool_versions) > tool_binding_limit:
            raise CapabilityError('工具版本绑定超过上限（最多 %d 个）' % tool_binding_limit)
        approval_raw = raw.get('approval') or {}
        if not isinstance(approval_raw, dict):
            raise CapabilityError('approval binding must be an object')
        approval_tools = approval_raw.get('tools') or {}
        if not isinstance(approval_tools, dict):
            raise CapabilityError('approval.tools must be an object')
        slots_raw = raw.get('slot_policy') or {}
        slot_policy = {}
        if slots_raw:
            if not isinstance(slots_raw, dict):
                raise CapabilityError('slot_policy must be an object')
            def limit(name, default, maximum):
                try:
                    value = int(slots_raw.get(name, default))
                except (TypeError, ValueError):
                    raise CapabilityError(name + ' must be an integer') from None
                if value < 0 or value > maximum:
                    raise CapabilityError('%s must be 0..%s' % (name, maximum))
                return value
            kinds = slots_raw.get('sandbox_kinds') or []
            if not isinstance(kinds, list) or any(
                    kind not in ('code', 'browser', 'aio') for kind in kinds):
                raise CapabilityError(
                    'sandbox_kinds must contain code, browser or aio')
            slot_policy = {
                'sandbox_max': limit('sandbox_max', 4, 20),
                'mcp_max': limit('mcp_max', 3, 10),
                'knowledge_max': limit('knowledge_max', 10, 50),
                'skill_max': limit('skill_max', 20, 100),
                'sandbox_kinds': list(dict.fromkeys(kinds))}
        return {'memory': memory, 'skill_version_ids': skills,
                'knowledge_version_ids': knowledge, 'mcp': mcp,
                'mcp_external': external,
                'tool_version_ids': tool_versions,
                'slot_policy': slot_policy,
                'loop': normalize_loop(raw.get('loop')),
                'tools': {'code': bool(tools_raw.get('code')),
                          'browser': bool(tools_raw.get('browser'))},
                'approval': {'tools': {
                    'code': bool(approval_tools.get('code')),
                    'browser': bool(approval_tools.get('browser')),
                    'mcp_external': bool(approval_tools.get('mcp_external'))}}}

    def runtime_context(self, owner, capabilities):
        caps = capabilities if isinstance(capabilities, dict) else {}
        skills = []
        for vid in caps.get('skill_version_ids') or []:
            version = self.skill_version(owner, vid)
            if version and version['state'] == 'ACTIVE':
                skills.append({'id': version['id'], 'name': version['name'],
                               'content': version['content'],
                               'content_sha256': version['content_sha256'],
                               'description': version.get('description') or '',
                               'parameters': version.get('parameters') or {},
                               'checksum': version.get('checksum'),
                               'files': [f.get('path') for f in
                                         (version.get('manifest') or {}).get('files') or []]})
        from . import mcp_server
        mcp = dict(caps.get('mcp') or {})
        if mcp:
            mcp['tool_specs'] = mcp_server.tool_specs(mcp.get('tools') or [])
        external = []
        for binding in caps.get('mcp_external') or []:
            try:
                with self.ledger._tx() as con:
                    row = self._mcp_row(con, owner, binding.get('server_id'))
            except CapabilityError:
                continue
            if row['state'] not in ('ACTIVE', 'OFFLINE'):
                continue
            from . import mcp_projection
            try:
                with self.ledger._tx() as con:
                    mcp_projection.validate(con,owner,row,binding)
            except ValueError as exc:
                raise CapabilityError(str(exc)) from None
            if row.get('transport') != 'builtin' and not config.MCP_EXTERNAL_ENABLED:
                continue
            selected = set(binding.get('tools') or [])
            tools = [tool for tool in row['tools'] or []
                     if tool.get('name') in selected]
            external.append({'id': row['id'], 'name': binding.get('name') or row['name'],
                             'tools': tools})
        return {
            'memory': caps.get('memory') or {'session': False,
                                             'long_term': False},
            'skills': skills,
            'knowledge_version_ids': list(caps.get('knowledge_version_ids') or []),
            'mcp': mcp,
            'mcp_external': external,
            'tool_versions': [
                {'id': version['id'], 'name': version['tool_name'],
                 'kind': version['tool_kind'],
                 'execution_mode': version['execution_mode'],
                 'timeout_seconds': version['timeout_seconds']}
                for version in (
                    self.get_tool_version(owner, vid)
                    for vid in caps.get('tool_version_ids') or [])
                if version['state'] == 'ACTIVE'],
            'loop': normalize_loop(caps.get('loop')),
            'tools': caps.get('tools') or {'code': False, 'browser': False},
            'approval': caps.get('approval') or {
                'tools': {'code': False, 'browser': False}},
        }
