"""Batch A product layer: agents, versions, deployments, sessions, turns, workspace.

Uses the same PostgreSQL ledger as the task platform.  It deliberately keeps
the legacy product semantics (immutable publication, session pinned to a
version, owner isolation) while replacing SQLite/single-node state.
"""
import hashlib
import json
import secrets
import uuid

TERMINAL = ('SUCCEEDED', 'FAILED', 'CANCELLED')

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_drafts (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  mode TEXT NOT NULL,
  system_prompt TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  source_sha256 TEXT,
  dependency_profile TEXT NOT NULL DEFAULT 'stdlib-v1',
  runtime_kind TEXT NOT NULL,
  model_connection_id TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(agent_id)
);
CREATE TABLE IF NOT EXISTS agent_versions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  seq INT NOT NULL,
  mode TEXT NOT NULL,
  system_prompt TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  source_sha256 TEXT,
  dependency_profile TEXT NOT NULL DEFAULT 'stdlib-v1',
  runtime_kind TEXT NOT NULL,
  model_connection_id TEXT,
  debug BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(agent_id, seq)
);
CREATE TABLE IF NOT EXISTS agent_publications (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  version_id TEXT NOT NULL REFERENCES agent_versions(id),
  state TEXT NOT NULL DEFAULT 'ONLINE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_deployments (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  publication_id TEXT NOT NULL REFERENCES agent_publications(id),
  active_version_id TEXT NOT NULL REFERENCES agent_versions(id),
  generation INT NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  endpoint_token_hash TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_sessions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  version_id TEXT NOT NULL REFERENCES agent_versions(id),
  title TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  revision INT NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS agent_turns (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  seq INT NOT NULL,
  input_text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'QUEUED',
  job_id TEXT,
  assistant_message TEXT,
  result JSONB,
  checkpoint JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ,
  UNIQUE(session_id, seq)
);
CREATE TABLE IF NOT EXISTS agent_executions (
  id TEXT PRIMARY KEY,
  turn_id TEXT NOT NULL REFERENCES agent_turns(id),
  job_id TEXT NOT NULL UNIQUE,
  runtime_kind TEXT NOT NULL,
  runtime_ref TEXT,
  version_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'QUEUED',
  model_calls INT NOT NULL DEFAULT 0,
  input_tokens INT NOT NULL DEFAULT 0,
  output_tokens INT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS session_files (
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  name TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INT NOT NULL,
  revision INT NOT NULL,
  version INT NOT NULL DEFAULT 1,
  artifact BOOLEAN NOT NULL DEFAULT FALSE,
  deleted BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(session_id, name)
);
CREATE TABLE IF NOT EXISTS session_file_versions (
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  name TEXT NOT NULL,
  version INT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INT NOT NULL,
  revision INT NOT NULL,
  artifact BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(session_id, name, version)
);
CREATE TABLE IF NOT EXISTS model_connections (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  secret_ref TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS usage_events (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  agent_id TEXT,
  session_id TEXT,
  execution_id TEXT,
  kind TEXT NOT NULL,
  quantity INT NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT 'count',
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS audit_events (
  id TEXT PRIMARY KEY,
  owner_id TEXT,
  actor TEXT,
  action TEXT NOT NULL,
  resource TEXT,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_turns_session ON agent_turns(session_id, seq);
CREATE INDEX IF NOT EXISTS session_files_session ON session_files(session_id);
CREATE INDEX IF NOT EXISTS session_file_versions_file
  ON session_file_versions(session_id, name, version);
-- Migration for databases created before Workspace kept per-file versions.
ALTER TABLE session_files ADD COLUMN IF NOT EXISTS version INT NOT NULL DEFAULT 1;
-- Migration for databases created before debug snapshots were separated from
-- publishable versions.
ALTER TABLE agent_versions ADD COLUMN IF NOT EXISTS debug BOOLEAN NOT NULL DEFAULT FALSE;
-- One execution row per ledger job: retries/requeues reuse it instead of
-- accumulating duplicate usage rows.
CREATE UNIQUE INDEX IF NOT EXISTS agent_executions_job ON agent_executions(job_id);
"""

MODE_CONFIGURED = 'configured'
MODE_BYO = 'byo'
MAX_FILE_VERSIONS = 100


def _id():
    return str(uuid.uuid4())


def _sha(text):
    return hashlib.sha256((text or '').encode()).hexdigest()


class ProductError(ValueError):
    pass


class ProductStore:
    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def _own_agent(con, owner, agent_id):
        rows = con.run(
            """SELECT 1 FROM platform_agents
                WHERE id=:a AND user_id=:o AND deleted_at IS NULL""",
            a=agent_id, o=owner)
        return bool(rows)

    def init(self):
        with self.ledger._tx() as con:
            # CREATE TABLE IF NOT EXISTS is not race-free in PostgreSQL when
            # several api/worker/reconciler pods start together.  Serialize
            # schema bootstrap across processes.
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-product-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)

    # ------------------------------------------------------------- drafts
    def get_draft(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,mode,system_prompt,source,source_sha256,
                          dependency_profile,runtime_kind,model_connection_id,updated_at
                     FROM agent_drafts WHERE agent_id=:a AND owner_id=:o""",
                a=agent_id, o=owner)
            return self._draft_row(rows[0]) if rows else None

    @staticmethod
    def _draft_row(row):
        return {'id': row[0], 'agent_id': row[1], 'owner_id': row[2],
                'mode': row[3], 'system_prompt': row[4], 'source': row[5],
                'source_sha256': row[6], 'dependency_profile': row[7],
                'runtime_kind': row[8], 'model_connection_id': row[9],
                'updated_at': row[10]}

    def save_draft(self, owner, agent_id, mode, runtime_kind, system_prompt='',
                   source='', dependency_profile='stdlib-v1',
                   model_connection_id=None):
        if mode not in (MODE_CONFIGURED, MODE_BYO):
            raise ProductError('invalid mode')
        if runtime_kind not in ('container', 'cube', 'vm'):
            raise ProductError('runtime_kind=container|cube|vm required')
        if mode == MODE_CONFIGURED:
            source = ''
            if not (system_prompt or '').strip():
                raise ProductError('configured agent requires instructions')
        else:
            if not (source or '').strip():
                raise ProductError('BYO agent requires source')
            if len(source.encode()) > 30000:
                raise ProductError('source exceeds 30KB')
        digest = _sha(source) if mode == MODE_BYO else None
        with self.ledger._tx() as con:
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            rows = con.run(
                """INSERT INTO agent_drafts(id,agent_id,owner_id,mode,system_prompt,source,
                       source_sha256,dependency_profile,runtime_kind,model_connection_id,updated_at)
                   VALUES(:i,:a,:o,:m,:s,:src,:h,:d,:r,:mc,now())
                   ON CONFLICT(agent_id) DO UPDATE SET mode=excluded.mode,
                     system_prompt=excluded.system_prompt, source=excluded.source,
                     source_sha256=excluded.source_sha256,
                     dependency_profile=excluded.dependency_profile,
                     runtime_kind=excluded.runtime_kind,
                     model_connection_id=excluded.model_connection_id, updated_at=now()
                   RETURNING id""",
                i=_id(), a=agent_id, o=owner, m=mode, s=system_prompt,
                src=source, h=digest, d=dependency_profile, r=runtime_kind,
                mc=model_connection_id)
            return rows[0][0]

    # ------------------------------------------------------------- versions
    def create_version(self, owner, agent_id, mode, runtime_kind, system_prompt,
                       source='', dependency_profile='stdlib-v1',
                       model_connection_id=None, debug=False):
        if mode not in (MODE_CONFIGURED, MODE_BYO):
            raise ProductError('invalid mode')
        if runtime_kind not in ('container', 'cube', 'vm'):
            raise ProductError('runtime_kind=container|cube|vm required')
        if mode == MODE_CONFIGURED:
            if not (system_prompt or '').strip():
                raise ProductError('configured agent requires instructions')
            source = ''
        else:
            if not (source or '').strip():
                raise ProductError('BYO agent requires source')
            if len(source.encode()) > 30000:
                raise ProductError('source exceeds 30KB')
        if not debug and not self.check_quota(owner, 'versions_per_agent',
                                              agent_id=agent_id):
            raise ProductError('version quota exceeded')
        digest = _sha(source) if mode == MODE_BYO else None
        with self.ledger._tx() as con:
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            con.run("SELECT pg_advisory_xact_lock(hashtext(:a))", a=agent_id)
            rows = con.run("SELECT COALESCE(MAX(seq),0)+1 FROM agent_versions WHERE agent_id=:a", a=agent_id)
            seq = rows[0][0]
            vid = _id()
            con.run(
                """INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,system_prompt,
                       source,source_sha256,dependency_profile,runtime_kind,model_connection_id,debug)
                   VALUES(:i,:a,:o,:seq,:m,:s,:src,:h,:d,:r,:mc,:dbg)""",
                i=vid, a=agent_id, o=owner, seq=seq, m=mode, s=system_prompt,
                src=source, h=digest, d=dependency_profile, r=runtime_kind,
                mc=model_connection_id, dbg=bool(debug))
            return {'id': vid, 'seq': seq, 'source_sha256': digest}

    def list_versions(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,mode,system_prompt,source,source_sha256,dependency_profile,
                          runtime_kind,model_connection_id,debug,created_at
                     FROM agent_versions WHERE agent_id=:a AND owner_id=:o ORDER BY seq""",
                a=agent_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'mode': r[2], 'system_prompt': r[3],
                     'source': r[4], 'source_sha256': r[5], 'dependency_profile': r[6],
                     'runtime_kind': r[7], 'model_connection_id': r[8],
                     'debug': r[9], 'created_at': r[10]} for r in rows]

    def get_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,seq,mode,system_prompt,source,source_sha256,
                          dependency_profile,runtime_kind,model_connection_id,debug
                     FROM agent_versions WHERE id=:i AND owner_id=:o""",
                i=version_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2], 'seq': r[3],
                    'mode': r[4], 'system_prompt': r[5], 'source': r[6],
                    'source_sha256': r[7], 'dependency_profile': r[8],
                    'runtime_kind': r[9], 'model_connection_id': r[10],
                    'debug': r[11]}

    # ---------------------------------------------------------- publications
    def publish(self, owner, agent_id, version_id):
        with self.ledger._tx() as con:
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            rows = con.run(
                """SELECT 1 FROM agent_versions
                    WHERE id=:v AND agent_id=:a AND owner_id=:o AND debug=FALSE""",
                v=version_id, a=agent_id, o=owner)
            if not rows:
                raise ProductError('version not found')
            # Publications are immutable service revisions.  Earlier ones stay
            # ONLINE so a deployment can switch back (rollback) without
            # republishing; sessions remain pinned to their own version.
            pid = _id()
            con.run("""INSERT INTO agent_publications(id,agent_id,owner_id,version_id,state)
                       VALUES(:i,:a,:o,:v,'ONLINE')""",
                    i=pid, a=agent_id, o=owner, v=version_id)
            return {'id': pid, 'version_id': version_id}

    def list_publications(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT p.id,p.version_id,p.state,p.created_at,v.seq
                     FROM agent_publications p JOIN agent_versions v ON v.id=p.version_id
                    WHERE p.agent_id=:a AND p.owner_id=:o ORDER BY p.created_at""",
                a=agent_id, o=owner)
            return [{'id': r[0], 'version_id': r[1], 'state': r[2],
                     'created_at': r[3], 'version_seq': r[4]} for r in rows]

    # --------------------------------------------------------------- debug
    def debug_session(self, owner, agent_id):
        draft = self.get_draft(owner, agent_id)
        if not draft:
            raise ProductError('save a draft first')
        if not self.check_quota(owner, 'sessions_per_agent', agent_id=agent_id):
            raise ProductError('session quota exceeded')
        version = self.create_version(
            owner, agent_id, draft['mode'], draft['runtime_kind'],
            draft['system_prompt'], draft['source'], draft['dependency_profile'],
            draft['model_connection_id'], debug=True)
        with self.ledger._tx() as con:
            pid = _id()
            con.run("""INSERT INTO agent_publications(id,agent_id,owner_id,version_id,state)
                       VALUES(:i,:a,:o,:v,'DEBUG')""",
                    i=pid, a=agent_id, o=owner, v=version['id'])
            did = _id()
            token = secrets.token_urlsafe(24)
            con.run("""INSERT INTO agent_deployments(id,agent_id,owner_id,name,publication_id,
                       active_version_id,state,endpoint_token_hash)
                       VALUES(:i,:a,:o,'debug',:p,:v,'DEBUG',:h)""",
                    i=did, a=agent_id, o=owner, p=pid, v=version['id'], h=_sha(token))
            sid = _id()
            con.run("""INSERT INTO agent_sessions(id,agent_id,owner_id,deployment_id,version_id,title)
                       VALUES(:i,:a,:o,:d,:v,'调试会话')""",
                    i=sid, a=agent_id, o=owner, d=did, v=version['id'])
            return {'session_id': sid, 'deployment_id': did,
                    'version_id': version['id'], 'seq': version['seq']}

    # ---------------------------------------------------------- deployments
    def deploy(self, owner, agent_id, publication_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT version_id FROM agent_publications
                    WHERE id=:p AND agent_id=:a AND owner_id=:o AND state='ONLINE'""",
                p=publication_id, a=agent_id, o=owner)
            if not rows:
                raise ProductError('online publication not found')
            token = secrets.token_urlsafe(24)
            did = _id()
            con.run(
                """INSERT INTO agent_deployments(id,agent_id,owner_id,name,publication_id,
                       active_version_id,endpoint_token_hash)
                   VALUES(:i,:a,:o,:n,:p,:v,:h)""",
                i=did, a=agent_id, o=owner, n=name, p=publication_id,
                v=rows[0][0], h=_sha(token))
            return {'id': did, 'publication_id': publication_id,
                    'version_id': rows[0][0], 'endpoint_token': token}

    def list_deployments(self, owner, agent_id=None):
        with self.ledger._tx() as con:
            if agent_id:
                rows = con.run(
                    """SELECT id,agent_id,name,publication_id,active_version_id,generation,
                              state,created_at,updated_at FROM agent_deployments
                        WHERE owner_id=:o AND agent_id=:a ORDER BY created_at""",
                    o=owner, a=agent_id)
            else:
                rows = con.run(
                    """SELECT id,agent_id,name,publication_id,active_version_id,generation,
                              state,created_at,updated_at FROM agent_deployments
                        WHERE owner_id=:o ORDER BY created_at""", o=owner)
            return [{'id': r[0], 'agent_id': r[1], 'name': r[2],
                     'publication_id': r[3], 'active_version_id': r[4],
                     'generation': r[5], 'state': r[6], 'created_at': r[7],
                     'updated_at': r[8]} for r in rows]

    def get_deployment(self, owner, deployment_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,name,publication_id,active_version_id,
                          generation,state,created_at,updated_at FROM agent_deployments
                    WHERE id=:i AND owner_id=:o""", i=deployment_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2], 'name': r[3],
                    'publication_id': r[4], 'active_version_id': r[5],
                    'generation': r[6], 'state': r[7], 'created_at': r[8],
                    'updated_at': r[9]}

    def deployment_by_token(self, deployment_id, token):
        if not token:
            return None
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,active_version_id,state
                     FROM agent_deployments WHERE id=:i AND endpoint_token_hash=:h""",
                i=deployment_id, h=_sha(token))
            if not rows or rows[0][4] != 'ACTIVE':
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2],
                    'active_version_id': r[3], 'state': r[4]}

    def switch_deployment(self, owner, deployment_id, publication_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT version_id FROM agent_publications
                    WHERE id=:p AND owner_id=:o AND state='ONLINE'
                      AND agent_id=(SELECT agent_id FROM agent_deployments WHERE id=:d)""",
                p=publication_id, o=owner, d=deployment_id)
            if not rows:
                raise ProductError('online publication not found for this deployment')
            vid = rows[0][0]
            con.run(
                """UPDATE agent_deployments SET publication_id=:p, active_version_id=:v,
                       generation=generation+1, updated_at=now()
                    WHERE id=:d AND owner_id=:o""",
                p=publication_id, v=vid, d=deployment_id, o=owner)
            return vid

    # -------------------------------------------------------------- sessions
    def create_session(self, owner, deployment_id, title=''):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT agent_id,active_version_id,state FROM agent_deployments
                    WHERE id=:d AND owner_id=:o""", d=deployment_id, o=owner)
            if not rows or rows[0][2] != 'ACTIVE':
                raise ProductError('deployment is not active')
            if not self.check_quota(owner, 'sessions_per_agent', agent_id=rows[0][0]):
                raise ProductError('session quota exceeded')
            sid = _id()
            con.run(
                """INSERT INTO agent_sessions(id,agent_id,owner_id,deployment_id,version_id,title)
                   VALUES(:i,:a,:o,:d,:v,:t)""",
                i=sid, a=rows[0][0], o=owner, d=deployment_id,
                v=rows[0][1], t=title or '新会话')
            return {'id': sid, 'agent_id': rows[0][0], 'version_id': rows[0][1],
                    'deployment_id': deployment_id, 'revision': 1, 'state': 'ACTIVE'}

    def get_session(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,deployment_id,version_id,title,state,
                          revision,created_at,closed_at FROM agent_sessions
                    WHERE id=:i AND owner_id=:o""", i=session_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2],
                    'deployment_id': r[3], 'version_id': r[4], 'title': r[5],
                    'state': r[6], 'revision': r[7], 'created_at': r[8],
                    'closed_at': r[9]}

    def list_sessions(self, owner, agent_id=None):
        with self.ledger._tx() as con:
            if agent_id:
                rows = con.run(
                    """SELECT id,agent_id,deployment_id,version_id,title,state,revision,
                              created_at,closed_at FROM agent_sessions
                        WHERE owner_id=:o AND agent_id=:a ORDER BY created_at DESC""",
                    o=owner, a=agent_id)
            else:
                rows = con.run(
                    """SELECT id,agent_id,deployment_id,version_id,title,state,revision,
                              created_at,closed_at FROM agent_sessions
                        WHERE owner_id=:o ORDER BY created_at DESC LIMIT 200""", o=owner)
            return [{'id': r[0], 'agent_id': r[1], 'deployment_id': r[2],
                     'version_id': r[3], 'title': r[4], 'state': r[5],
                     'revision': r[6], 'created_at': r[7], 'closed_at': r[8]}
                    for r in rows]

    def close_session(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE agent_sessions SET state='CLOSED',closed_at=now()
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' RETURNING id""",
                i=session_id, o=owner)
            return bool(rows)

    def active_turns(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,job_id FROM agent_turns
                    WHERE session_id=:s AND owner_id=:o
                      AND state IN ('QUEUED','RUNNING','RECOVERING') ORDER BY seq""",
                s=session_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'job_id': r[2]} for r in rows]

    # ---------------------------------------------------------------- turns
    def create_turn(self, owner, session_id, input_text):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT state FROM agent_sessions WHERE id=:i AND owner_id=:o""",
                i=session_id, o=owner)
            if not rows or rows[0][0] != 'ACTIVE':
                raise ProductError('session is not active')
            con.run("SELECT pg_advisory_xact_lock(hashtext(:s))", s=session_id)
            active = con.run(
                """SELECT 1 FROM agent_turns WHERE session_id=:s
                    AND state IN ('QUEUED','RUNNING','RECOVERING') LIMIT 1""",
                s=session_id)
            if active:
                raise ProductError('session already has an active turn')
            rows = con.run("SELECT COALESCE(MAX(seq),0)+1 FROM agent_turns WHERE session_id=:s", s=session_id)
            seq = rows[0][0]
            tid = _id()
            con.run(
                """INSERT INTO agent_turns(id,session_id,owner_id,seq,input_text,state)
                   VALUES(:i,:s,:o,:n,:x,'QUEUED')""",
                i=tid, s=session_id, o=owner, n=seq, x=input_text)
            return {'id': tid, 'seq': seq, 'state': 'QUEUED'}

    def attach_turn_job(self, turn_id, job_id):
        with self.ledger._tx() as con:
            con.run("UPDATE agent_turns SET job_id=:j WHERE id=:i", j=job_id, i=turn_id)

    def list_turns(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,input_text,state,assistant_message,result,checkpoint,
                          error,created_at,completed_at FROM agent_turns
                    WHERE session_id=:s AND owner_id=:o ORDER BY seq""",
                s=session_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'input': r[2], 'state': r[3],
                     'assistant_message': r[4], 'result': r[5], 'checkpoint': r[6],
                     'error': r[7], 'created_at': r[8], 'completed_at': r[9]}
                    for r in rows]

    def get_turn(self, turn_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,session_id,owner_id,seq,input_text,state,job_id,
                          assistant_message,result,checkpoint,error
                     FROM agent_turns WHERE id=:i""", i=turn_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'session_id': r[1], 'owner_id': r[2], 'seq': r[3],
                    'input': r[4], 'state': r[5], 'job_id': r[6],
                    'assistant_message': r[7], 'result': r[8],
                    'checkpoint': r[9], 'error': r[10]}

    def finish_turn(self, turn_id, state, assistant_message=None, result=None,
                    checkpoint=None, error=None):
        """Close a turn once.  Late worker/reconciler writes cannot overwrite a
        terminal state (for example a user cancellation)."""
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE agent_turns SET state=:st,assistant_message=:m,
                       result=(:r)::jsonb,checkpoint=(:c)::jsonb,error=:e,completed_at=now()
                    WHERE id=:i AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                   RETURNING session_id""",
                i=turn_id, st=state, m=assistant_message,
                r=json.dumps(result or {}), c=json.dumps(checkpoint) if checkpoint is not None else None,
                e=error)
            if rows:
                con.run("UPDATE agent_sessions SET revision=revision+1 WHERE id=:s",
                        s=rows[0][0])
                return True
            return False

    def context(self, turn_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.session_id,t.seq,t.input_text,s.version_id,s.agent_id,s.owner_id
                     FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                    WHERE t.id=:i""", i=turn_id)
            if not rows:
                return None
            t = rows[0]
            v = con.run(
                """SELECT id,seq,mode,system_prompt,source,runtime_kind,model_connection_id
                     FROM agent_versions WHERE id=:v""", v=t[4])[0]
            hist = con.run(
                """SELECT input_text,assistant_message,checkpoint FROM agent_turns
                    WHERE session_id=:s AND state='SUCCEEDED' AND seq < :n ORDER BY seq""",
                s=t[1], n=t[2])
            history = []
            checkpoint = None
            for h in hist[-11:]:
                history.append({'role': 'user', 'content': {'text': h[0]}})
                history.append({'role': 'assistant', 'content': h[1]})
                if h[2] is not None:
                    checkpoint = h[2]
            files = con.run(
                """SELECT name,sha256,bytes,artifact FROM session_files
                    WHERE session_id=:s AND deleted=FALSE ORDER BY name""", s=t[1])
            return {'turn_id': t[0], 'session_id': t[1], 'seq': t[2],
                    'input': t[3], 'version_id': t[4], 'agent_id': t[5],
                    'owner_id': t[6], 'mode': v[2], 'system_prompt': v[3],
                    'source': v[4], 'runtime_kind': v[5],
                    'model_connection_id': v[6], 'history': history,
                    'checkpoint': checkpoint,
                    'files': [{'name': f[0], 'sha256': f[1], 'bytes': f[2],
                               'artifact': f[3]} for f in files]}

    # -------------------------------------------------------------- workspace
    def list_files(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT f.name,f.sha256,f.bytes,f.revision,f.version,f.artifact,f.created_at
                     FROM session_files f JOIN agent_sessions s ON s.id=f.session_id
                    WHERE f.session_id=:s AND s.owner_id=:o AND f.deleted=FALSE
                    ORDER BY f.name""", s=session_id, o=owner)
            return [{'name': r[0], 'sha256': r[1], 'bytes': r[2],
                     'revision': r[3], 'version': r[4], 'artifact': r[5],
                     'created_at': r[6]} for r in rows]

    def file(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT f.name,f.sha256,f.bytes,f.revision,f.version,f.artifact,f.created_at
                     FROM session_files f JOIN agent_sessions s ON s.id=f.session_id
                    WHERE f.session_id=:s AND s.owner_id=:o AND f.name=:n AND f.deleted=FALSE""",
                s=session_id, o=owner, n=name)
            if not rows:
                return None
            r = rows[0]
            return {'name': r[0], 'sha256': r[1], 'bytes': r[2],
                    'revision': r[3], 'version': r[4], 'artifact': r[5],
                    'created_at': r[6]}

    def list_file_versions(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.version,v.sha256,v.bytes,v.revision,v.artifact,v.created_at
                     FROM session_file_versions v
                     JOIN agent_sessions s ON s.id=v.session_id
                    WHERE v.session_id=:s AND s.owner_id=:o AND v.name=:n
                    ORDER BY v.version DESC""",
                s=session_id, o=owner, n=name)
            return [{'version': r[0], 'sha256': r[1], 'bytes': r[2],
                     'revision': r[3], 'artifact': r[4], 'created_at': r[5]}
                    for r in rows]

    def file_version(self, owner, session_id, name, version):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.version,v.sha256,v.bytes,v.revision,v.artifact,v.created_at
                     FROM session_file_versions v
                     JOIN agent_sessions s ON s.id=v.session_id
                    WHERE v.session_id=:s AND s.owner_id=:o
                      AND v.name=:n AND v.version=:ver""",
                s=session_id, o=owner, n=name, ver=version)
            if not rows:
                return None
            r = rows[0]
            return {'version': r[0], 'sha256': r[1], 'bytes': r[2],
                    'revision': r[3], 'artifact': r[4], 'created_at': r[5]}

    def commit_file(self, owner, session_id, name, data, artifact=False):
        digest = hashlib.sha256(data).hexdigest()
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT revision FROM agent_sessions WHERE id=:s AND owner_id=:o""",
                s=session_id, o=owner)
            if not rows:
                raise ProductError('session not found')
            rev = rows[0][0]
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k=session_id + '/' + name)
            current = con.run(
                """SELECT version,sha256,artifact FROM session_files
                    WHERE session_id=:s AND name=:n""",
                s=session_id, n=name)
            if current and current[0][1] == digest:
                artifact = artifact or bool(current[0][2])
                con.run(
                    """UPDATE session_files SET revision=:r,artifact=:a,deleted=FALSE
                        WHERE session_id=:s AND name=:n""",
                    r=rev, a=artifact, s=session_id, n=name)
                return {'name': name, 'sha256': digest, 'bytes': len(data),
                        'revision': rev, 'version': int(current[0][0]),
                        'artifact': artifact, 'unchanged': True}
            history = con.run(
                """SELECT COALESCE(MAX(version),0) FROM session_file_versions
                    WHERE session_id=:s AND name=:n""",
                s=session_id, n=name)
            version = max(int(history[0][0] or 0),
                          int(current[0][0]) if current else 0) + 1
            if version > MAX_FILE_VERSIONS:
                raise ProductError('file version quota exceeded')
            con.run(
                """INSERT INTO session_file_versions(session_id,name,version,sha256,
                       bytes,revision,artifact)
                   VALUES(:s,:n,:v,:h,:b,:r,:a)""",
                s=session_id, n=name, v=version, h=digest, b=len(data),
                r=rev, a=artifact)
            con.run(
                """INSERT INTO session_files(session_id,name,sha256,bytes,revision,
                       version,artifact)
                   VALUES(:s,:n,:h,:b,:r,:v,:a)
                   ON CONFLICT(session_id,name) DO UPDATE SET sha256=excluded.sha256,
                     bytes=excluded.bytes,revision=excluded.revision,
                     version=excluded.version,artifact=excluded.artifact,
                     deleted=FALSE,created_at=now()""",
                s=session_id, n=name, h=digest, b=len(data), r=rev,
                v=version, a=artifact)
            return {'name': name, 'sha256': digest, 'bytes': len(data),
                    'revision': rev, 'version': version, 'artifact': artifact}

    def delete_file(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE session_files f SET deleted=TRUE
                     FROM agent_sessions s
                    WHERE f.session_id=s.id AND f.session_id=:s AND s.owner_id=:o
                      AND f.name=:n RETURNING f.name""",
                s=session_id, o=owner, n=name)
            return bool(rows)

    # ---------------------------------------------------------- model/usage
    def model_connection(self, owner, connection_id=None):
        with self.ledger._tx() as con:
            if connection_id:
                rows = con.run(
                    """SELECT id,name,base_url,model,secret_ref,state FROM model_connections
                        WHERE id=:i AND owner_id=:o""", i=connection_id, o=owner)
            else:
                rows = con.run(
                    """SELECT id,name,base_url,model,secret_ref,state FROM model_connections
                        WHERE owner_id=:o AND state='ACTIVE' ORDER BY created_at LIMIT 1""", o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'name': r[1], 'base_url': r[2], 'model': r[3],
                    'secret_ref': r[4], 'state': r[5]}

    def create_model_connection(self, owner, name, base_url, model, secret_ref):
        with self.ledger._tx() as con:
            cid = _id()
            con.run(
                """INSERT INTO model_connections(id,owner_id,name,base_url,model,secret_ref)
                   VALUES(:i,:o,:n,:b,:m,:s)""",
                i=cid, o=owner, n=name, b=base_url, m=model, s=secret_ref)
            return cid

    def record_usage(self, owner, kind, quantity=1, unit='count', agent_id=None,
                     session_id=None, execution_id=None, detail=None):
        with self.ledger._tx() as con:
            con.run(
                """INSERT INTO usage_events(id,owner_id,agent_id,session_id,execution_id,
                       kind,quantity,unit,detail)
                   VALUES(:i,:o,:a,:s,:e,:k,:q,:u,(:d)::jsonb)""",
                i=_id(), o=owner, a=agent_id, s=session_id, e=execution_id,
                k=kind, q=quantity, u=unit, d=json.dumps(detail or {}))

    def usage(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT kind,COALESCE(SUM(quantity),0) FROM usage_events
                    WHERE owner_id=:o GROUP BY kind""", o=owner)
            totals = {r[0]: int(r[1]) for r in rows}
            recent = con.run(
                """SELECT kind,quantity,unit,detail,created_at FROM usage_events
                    WHERE owner_id=:o ORDER BY created_at DESC LIMIT 20""", o=owner)
            return {'totals': totals,
                    'recent': [{'kind': r[0], 'quantity': r[1], 'unit': r[2],
                                'detail': r[3], 'created_at': r[4]} for r in recent]}

    def audit(self, owner, actor, action, resource=None, detail=None):
        with self.ledger._tx() as con:
            con.run(
                """INSERT INTO audit_events(id,owner_id,actor,action,resource,detail)
                   VALUES(:i,:o,:a,:ac,:r,(:d)::jsonb)""",
                i=_id(), o=owner, a=actor, ac=action, r=resource,
                d=json.dumps(detail or {}))

    def recent_audit(self, owner=None, limit=100):
        with self.ledger._tx() as con:
            if owner:
                rows = con.run(
                    """SELECT owner_id,actor,action,resource,detail,created_at
                         FROM audit_events WHERE owner_id=:o ORDER BY created_at DESC LIMIT :l""",
                    o=owner, l=limit)
            else:
                rows = con.run(
                    """SELECT owner_id,actor,action,resource,detail,created_at
                         FROM audit_events ORDER BY created_at DESC LIMIT :l""", l=limit)
            return [{'owner_id': r[0], 'actor': r[1], 'action': r[2],
                     'resource': r[3], 'detail': r[4], 'created_at': r[5]}
                    for r in rows]

    # --------------------------------------------------------- runtime bridge
    def turn_by_job(self, job_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,session_id,owner_id,seq,input_text,state,job_id
                     FROM agent_turns WHERE job_id=:j""", j=job_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'session_id': r[1], 'owner_id': r[2],
                    'seq': r[3], 'input': r[4], 'state': r[5], 'job_id': r[6]}

    def create_execution(self, turn, job_id, runtime_kind, version_id):
        with self.ledger._tx() as con:
            eid = _id()
            rows = con.run(
                """INSERT INTO agent_executions(id,turn_id,job_id,runtime_kind,version_id,state)
                   VALUES(:i,:t,:j,:k,:v,'RUNNING')
                   ON CONFLICT (job_id) DO UPDATE SET
                     turn_id=excluded.turn_id, runtime_kind=excluded.runtime_kind,
                     version_id=excluded.version_id, state='RUNNING',
                     updated_at=now()
                   RETURNING id""",
                i=eid, t=turn['id'], j=job_id, k=runtime_kind, v=version_id)
            return rows[0][0]

    def execution_by_job(self, job_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,turn_id,job_id,runtime_kind,runtime_ref,version_id,state,
                          model_calls,input_tokens,output_tokens
                     FROM agent_executions WHERE job_id=:j""", j=job_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'turn_id': r[1], 'job_id': r[2],
                    'runtime_kind': r[3], 'runtime_ref': r[4], 'version_id': r[5],
                    'state': r[6], 'model_calls': r[7], 'input_tokens': r[8],
                    'output_tokens': r[9]}

    def update_execution(self, job_id, runtime_ref=None, state=None,
                         model_calls=0, input_tokens=0, output_tokens=0):
        with self.ledger._tx() as con:
            con.run(
                """UPDATE agent_executions SET runtime_ref=COALESCE(:r,runtime_ref),
                       state=CASE WHEN state IN ('SUCCEEDED','FAILED','CANCELLED')
                                  THEN state ELSE COALESCE(:s,state) END,
                       model_calls=model_calls+:mc,
                       input_tokens=input_tokens+:it, output_tokens=output_tokens+:ot,
                       updated_at=now() WHERE job_id=:j""",
                j=job_id, r=runtime_ref, s=state, mc=model_calls,
                it=input_tokens, ot=output_tokens)

    def session_owner(self, session_id):
        with self.ledger._tx() as con:
            rows = con.run("SELECT owner_id,agent_id,state FROM agent_sessions WHERE id=:s",
                           s=session_id)
            return rows[0] if rows else None

    def set_turn_job(self, turn_id, job_id):
        self.attach_turn_job(turn_id, job_id)

    def turn_files(self, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT name,sha256,bytes,artifact FROM session_files
                    WHERE session_id=:s AND deleted=FALSE ORDER BY name""", s=session_id)
            return [{'name': r[0], 'sha256': r[1], 'bytes': r[2], 'artifact': r[3]}
                    for r in rows]

    # -------------------------------------------------------------- quotas
    def check_quota(self, owner, key, increment=1, **ctx):
        limits = {'agents': 20, 'versions_per_agent': 20, 'sessions_per_agent': 50,
                  'turns_per_session': 100, 'files_per_session': 64,
                  'session_bytes': 8388608}
        with self.ledger._tx() as con:
            if key == 'agents':
                rows = con.run("SELECT count(*) FROM platform_agents WHERE user_id=:o AND deleted_at IS NULL", o=owner)
            elif key == 'versions_per_agent':
                rows = con.run("SELECT count(*) FROM agent_versions WHERE agent_id=:a AND owner_id=:o AND debug=FALSE",
                               a=ctx.get('agent_id'), o=owner)
            elif key == 'sessions_per_agent':
                rows = con.run("SELECT count(*) FROM agent_sessions WHERE agent_id=:a AND owner_id=:o",
                               a=ctx.get('agent_id'), o=owner)
            elif key == 'turns_per_session':
                rows = con.run("SELECT count(*) FROM agent_turns WHERE session_id=:s",
                               s=ctx.get('session_id'))
            elif key == 'files_per_session':
                rows = con.run("SELECT count(*) FROM session_files WHERE session_id=:s AND deleted=FALSE",
                               s=ctx.get('session_id'))
            elif key == 'session_bytes':
                rows = con.run("SELECT COALESCE(SUM(bytes),0) FROM session_files WHERE session_id=:s AND deleted=FALSE",
                               s=ctx.get('session_id'))
            else:
                return True
            return int(rows[0][0]) + increment <= limits[key]
