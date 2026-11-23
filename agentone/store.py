"""Platform identity/agent tables on the same PostgreSQL instance."""
import hashlib
import json
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS platform_users (
  id TEXT PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  token_hash TEXT UNIQUE NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS platform_templates (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  runtime_kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS platform_agents (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  runtime_kind TEXT NOT NULL,
  spec JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at TIMESTAMPTZ
);
"""


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class PlatformStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-platform-schema'))")
            for statement in SCHEMA.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)

    # ------------------------------------------------------------------ users
    def seed_user(self, username, token, role="admin"):
        """Idempotent: an existing username keeps its token."""
        with self.ledger._tx() as con:
            rows = con.run(
                """INSERT INTO platform_users(id,username,token_hash,role)
                   VALUES(:id,:u,:h,:r)
                   ON CONFLICT (username) DO NOTHING RETURNING id""",
                id=str(uuid.uuid4()), u=username, h=token_hash(token), r=role,
            )
            return rows[0][0] if rows else None

    def create_user(self, username, token, role="user"):
        if role not in ("user", "admin"):
            raise ValueError("invalid role")
        with self.ledger._tx() as con:
            try:
                rows = con.run(
                    """INSERT INTO platform_users(id,username,token_hash,role)
                       VALUES(:i,:u,:h,:r) RETURNING id""",
                    i=str(uuid.uuid4()), u=username, h=token_hash(token), r=role)
            except Exception as exc:
                if getattr(exc, "args", None):
                    raise ValueError("username already exists")
                raise
            return rows[0][0]

    def list_users(self):
        with self.ledger._tx() as con:
            rows = con.run("SELECT id,username,role,created_at FROM platform_users ORDER BY created_at")
            return [{"id": r[0], "username": r[1], "role": r[2], "created_at": r[3]}
                    for r in rows]

    def user_by_token(self, token):
        if not token:
            return None
        with self.ledger._tx() as con:
            rows = con.run(
                "SELECT id,username,role FROM platform_users WHERE token_hash=:h",
                h=token_hash(token),
            )
            if not rows:
                return None
            return {"id": rows[0][0], "username": rows[0][1], "role": rows[0][2]}

    # ----------------------------------------------------------------- agents
    def create_agent(self, user_id, name, runtime_kind, spec):
        with self.ledger._tx() as con:
            rows = con.run(
                """INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec)
                   VALUES(:id,:u,:n,:k,(:s)::jsonb) RETURNING id""",
                id=str(uuid.uuid4()), u=user_id, n=name, k=runtime_kind,
                s=json.dumps(spec or {}),
            )
            return rows[0][0]

    def list_agents(self, user_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,spec,created_at,
                          COALESCE(spec->>'_lifecycle_state','ACTIVE')
                     FROM platform_agents
                    WHERE user_id=:u AND deleted_at IS NULL
                 ORDER BY created_at""", u=user_id,
            )
            return [
                {"id": r[0], "name": r[1], "runtime_kind": r[2],
                 "spec": r[3], "created_at": r[4], "state": r[5]}
                for r in rows
            ]

    def get_agent(self, user_id, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,spec,COALESCE(spec->>'_lifecycle_state','ACTIVE') FROM platform_agents
                    WHERE id=:a AND user_id=:u AND deleted_at IS NULL""",
                a=agent_id, u=user_id,
            )
            if not rows:
                return None
            return {"id": rows[0][0], "name": rows[0][1],
                    "runtime_kind": rows[0][2], "spec": rows[0][3], "state": rows[0][4]}

    # -------------------------------------------------------------- templates
    def create_template(self, user_id, name, runtime_kind, ref):
        with self.ledger._tx() as con:
            rows = con.run(
                """INSERT INTO platform_templates(id,user_id,name,runtime_kind,ref)
                   VALUES(:id,:u,:n,:k,:r) RETURNING id""",
                id=str(uuid.uuid4()), u=user_id, n=name, k=runtime_kind, r=ref)
            return rows[0][0]

    def list_templates(self, user_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,ref,created_at FROM platform_templates
                    WHERE user_id=:u ORDER BY created_at""", u=user_id)
            return [{"id": r[0], "name": r[1], "runtime_kind": r[2],
                     "ref": r[3], "created_at": r[4]} for r in rows]

    def get_template(self, user_id, template_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,ref FROM platform_templates
                    WHERE id=:t AND user_id=:u""", t=template_id, u=user_id)
            if not rows:
                return None
            return {"id": rows[0][0], "name": rows[0][1],
                    "runtime_kind": rows[0][2], "ref": rows[0][3]}

    def delete_template(self, user_id, template_id):
        with self.ledger._tx() as con:
            rows = con.run(
                "DELETE FROM platform_templates WHERE id=:t AND user_id=:u RETURNING id",
                t=template_id, u=user_id)
            return bool(rows)

    def delete_agent(self, user_id, agent_id):
        from .lifecycle import LifecycleStore
        LifecycleStore(self.ledger).transition(user_id, 'agents', agent_id, 'delete', user_id)
        return True
