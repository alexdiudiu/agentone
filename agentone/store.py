"""Platform identity/agent tables on the same PostgreSQL instance."""
import hashlib
import json
import uuid

from . import config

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
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-platform-schema'))")
            for statement in SCHEMA.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)
            from . import tenancy
            tenancy.ensure_columns(con, ("platform_users", "platform_agents",
                                         "platform_templates"))
            tenancy.enable_rls(con)
            tenancy.ensure_app_role(con)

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
            con.run("""INSERT INTO tenant_members(tenant_id,user_id,role)
                          VALUES(:t,:i,:r)
                       ON CONFLICT (tenant_id,user_id) DO NOTHING""",
                    t=config.TENANT_ID, i=rows[0][0], r=role)
            return rows[0][0]

    def list_users(self):
        with self.ledger._tx() as con:
            rows = con.run("SELECT id,username,role,created_at FROM platform_users ORDER BY created_at")
            return [{"id": r[0], "username": r[1], "role": r[2], "created_at": r[3]}
                    for r in rows]

    def list_tenant_members(self, tenant_id=None):
        # privileged: membership listing is a tenant-administration read; RLS
        # would otherwise make it return only the current request's tenant.
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT m.user_id,u.username,m.role,m.created_at
                     FROM tenant_members m
                     JOIN platform_users u ON u.id=m.user_id
                    WHERE m.tenant_id=:t ORDER BY m.created_at""",
                t=tenant_id or config.TENANT_ID)
        return [{"user_id": r[0], "username": r[1], "role": r[2],
                 "created_at": r[3]} for r in rows]

    def set_tenant_member_role(self, tenant_id, user_id, role):
        if role not in ("admin", "user"):
            raise ValueError("role must be admin or user")
        # privileged: role change is tenant administration; RLS must not block
        # writing the membership row for the target tenant.
        with self.ledger._tx(privileged=True) as con:
            # All admin-count checks for a tenant must serialize on the same
            # lock; otherwise two different admin rows can be demoted
            # concurrently and leave the tenant with zero admins.
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="tenant-admin:" + str(tenant_id))
            rows = con.run(
                """SELECT role FROM tenant_members
                    WHERE tenant_id=:t AND user_id=:u FOR UPDATE""",
                t=tenant_id, u=user_id)
            if not rows:
                raise ValueError("member not found")
            if rows[0][0] == "admin" and role != "admin":
                remaining = con.run(
                    """SELECT count(*) FROM tenant_members
                        WHERE tenant_id=:t AND role='admin' AND user_id<>:u""",
                    t=tenant_id, u=user_id)[0][0]
                if int(remaining) == 0:
                    raise ValueError("tenant must keep at least one admin")
            con.run("UPDATE tenant_members SET role=:r "
                    "WHERE tenant_id=:t AND user_id=:u",
                    r=role, t=tenant_id, u=user_id)
            con.run("UPDATE platform_users SET role=:r WHERE id=:u",
                    r=role, u=user_id)
        return {"user_id": user_id, "role": role}

    def create_tenant(self, name, owner_user_id):
        """Create a tenant with the given user as its first admin.

        Runs in a privileged context because tenant membership rows are the
        thing RLS would filter: provisioning a tenant boundary must not be
        constrained by any single tenant's policy.
        """
        name = str(name or "").strip()
        if not name or len(name.encode()) > 120:
            raise ValueError("tenant name required (<=120 bytes)")
        with self.ledger._tx(privileged=True) as con:
            tid = "tenant-" + uuid.uuid4().hex[:20]
            con.run("INSERT INTO tenants(id,name,state) VALUES(:i,:n,'ACTIVE')",
                    i=tid, n=name)
            con.run(
                """INSERT INTO tenant_members(tenant_id,user_id,role)
                   VALUES(:t,:u,'admin')""",
                t=tid, u=owner_user_id)
            return {"id": tid, "name": name, "state": "ACTIVE"}

    def list_tenants(self):
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT t.id,t.name,t.state,
                          (SELECT count(*) FROM tenant_members m
                            WHERE m.tenant_id=t.id)
                     FROM tenants t ORDER BY t.created_at""")
            return [{"id": r[0], "name": r[1], "state": r[2],
                     "member_count": int(r[3] or 0)} for r in rows]

    def add_tenant_member(self, tenant_id, user_id, role="user", actor_user_id=None):
        """Add an existing user to a tenant with the given role (privileged:
        membership is the RLS subject, not something RLS should filter)."""
        if role not in ("admin", "user"):
            raise ValueError("role must be admin or user")
        with self.ledger._tx(privileged=True) as con:
            members_exist = con.run(
                """SELECT 1 FROM tenants WHERE id=:t AND state='ACTIVE'""",
                t=tenant_id)
            if not members_exist:
                raise ValueError("tenant not found")
            user_exist = con.run(
                """SELECT 1 FROM platform_users WHERE id=:u""", u=user_id)
            if not user_exist:
                raise ValueError("user not found")
            con.run(
                """INSERT INTO tenant_members(tenant_id,user_id,role)
                   VALUES(:t,:u,:r)
                   ON CONFLICT (tenant_id,user_id)
                   DO UPDATE SET role=EXCLUDED.role""",
                t=tenant_id, u=user_id, r=role)
            return {"tenant_id": tenant_id, "user_id": user_id, "role": role}

    def get_tenant_quota(self, tenant_id):
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT version_limit,session_limit,usage_limit,updated_at
                     FROM tenant_quotas WHERE tenant_id=:t""", t=tenant_id)
            if not rows:
                return None
            r = rows[0]
            return {"tenant_id": tenant_id, "version_limit": r[0],
                    "session_limit": r[1], "usage_limit": r[2],
                    "updated_at": r[3]}

    def set_tenant_quota(self, tenant_id, version_limit=None,
                         session_limit=None, usage_limit=None):
        with self.ledger._tx(privileged=True) as con:
            members_exist = con.run(
                """SELECT 1 FROM tenants WHERE id=:t AND state='ACTIVE'""",
                t=tenant_id)
            if not members_exist:
                raise ValueError("tenant not found")
            con.run(
                """INSERT INTO tenant_quotas(
                       tenant_id,version_limit,session_limit,usage_limit,updated_at)
                   VALUES(:t,CAST(:v AS INT),CAST(:s AS INT),CAST(:u AS BIGINT),now())
                   ON CONFLICT (tenant_id) DO UPDATE SET
                     version_limit=EXCLUDED.version_limit,
                     session_limit=EXCLUDED.session_limit,
                     usage_limit=EXCLUDED.usage_limit,
                     updated_at=now()""",
                t=tenant_id, v=version_limit, s=session_limit, u=usage_limit)
            row = con.run(
                """SELECT version_limit,session_limit,usage_limit,updated_at
                     FROM tenant_quotas WHERE tenant_id=:t""", t=tenant_id)[0]
            return {"tenant_id": tenant_id, "version_limit": row[0],
                    "session_limit": row[1], "usage_limit": row[2],
                    "updated_at": row[3]}

    def user_by_token(self, token):
        if not token:
            return None
        # The token establishes the tenant before a request has an RLS context.
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                "SELECT id,username,role,tenant_id FROM platform_users WHERE token_hash=:h",
                h=token_hash(token),
            )
            if not rows:
                return None
            return {"id": rows[0][0], "username": rows[0][1], "role": rows[0][2],
                    "tenant_id": rows[0][3]}

    # ----------------------------------------------------------------- agents
    def create_agent(self, user_id, name, runtime_kind, spec):
        from provider.task_ledger import _effective_tenant
        with self.ledger._tx() as con:
            rows = con.run(
                """INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec,tenant_id)
                   VALUES(:id,:u,:n,:k,(:s)::jsonb,:t) RETURNING id""",
                id=str(uuid.uuid4()), u=user_id, n=name, k=runtime_kind,
                s=json.dumps(spec or {}), t=_effective_tenant(),
            )
            return rows[0][0]

    def list_agents(self, user_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,spec,created_at,
                          COALESCE(spec->>'_lifecycle_state','ACTIVE')
                     FROM platform_agents
                    WHERE user_id=:u AND deleted_at IS NULL
                      AND NOT (spec ? '_candidate_of')
                      AND NOT (spec ? 'runtime_only')
                 ORDER BY created_at""", u=user_id,
            )
            return [
                {"id": r[0], "name": r[1], "runtime_kind": r[2],
                 "spec": r[3], "created_at": r[4], "state": r[5]}
                for r in rows
            ]

    def get_agent(self, user_id, agent_id):
        from provider.task_ledger import _effective_tenant
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,runtime_kind,spec,COALESCE(spec->>'_lifecycle_state','ACTIVE') FROM platform_agents
                    WHERE id=:a AND user_id=:u AND deleted_at IS NULL
                      AND tenant_id=:t""",
                a=agent_id, u=user_id, t=_effective_tenant(),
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
