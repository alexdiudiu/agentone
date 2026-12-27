"""v67 policy substrate with v67.1 layers.

Layers:

* ``loop`` - loop execution, model calls, budgets, memory access (v68);
* ``tool`` - tool invocation, RAG, sandbox file/network policy (v67.1);
* ``app``  - customer application and endpoint access (v69).

Each tenant keeps an independent version chain per layer, so a loop policy
change cannot silently alter tool approvals.  Rules match namespaced actions
and structured ``when`` conditions over subject/resource/context.
"""
from contextlib import nullcontext
import hashlib
import json
import uuid

from . import tenancy

POLICY_TABLES = ("policy_versions", "policy_decisions", "policy_sets", "policy_set_versions", "policy_bindings")
LAYERS = ("loop", "tool", "app")
DEFAULT_LAYER = "tool"
# Reserved storage key, outside the API-generated tenant ID namespace.
PLATFORM_POLICY_KEY = "@platform"
EFFECTS = ("deny", "require_approval", "allow")
CONDITION_OPS = ("eq", "in", "not_in", "prefix", "suffix",
                 "gte", "lte", "gt", "lt", "exists")
TARGET_KINDS = ("workspace", "agent", "runtime", "mcp", "application")
TARGET_PRIORITY = {"application": 50, "mcp": 50, "agent": 40, "runtime": 40,
                   "workspace": 30}
_MISSING = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_versions (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  layer TEXT NOT NULL DEFAULT 'tool',
  revision INT NOT NULL,
  rules JSONB NOT NULL DEFAULT '{"rules":[]}'::jsonb,
  note TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_by TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS policy_decisions (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  layer TEXT NOT NULL DEFAULT 'tool',
  owner_id TEXT NOT NULL,
  job_id TEXT,
  subject JSONB NOT NULL,
  resource JSONB NOT NULL,
  action TEXT NOT NULL,
  context_sha TEXT NOT NULL,
  decision TEXT NOT NULL,
  reason TEXT,
  policy_version INT,
  rule_id TEXT,
  approval_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

MIGRATE = """
ALTER TABLE policy_versions
  ADD COLUMN IF NOT EXISTS layer TEXT NOT NULL DEFAULT 'tool';
ALTER TABLE policy_versions
  DROP CONSTRAINT IF EXISTS policy_versions_tenant_id_revision_key;
ALTER TABLE policy_decisions
  ADD COLUMN IF NOT EXISTS layer TEXT NOT NULL DEFAULT 'tool';
ALTER TABLE policy_decisions
  ADD COLUMN IF NOT EXISTS platform_policy_version INT,
  ADD COLUMN IF NOT EXISTS policy_scope TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS policy_versions_layer_revision
  ON policy_versions(tenant_id, layer, revision);
CREATE INDEX IF NOT EXISTS policy_versions_active_layer
  ON policy_versions(tenant_id, layer, state);
CREATE INDEX IF NOT EXISTS policy_decisions_tenant_layer
  ON policy_decisions(tenant_id, layer, created_at DESC);
CREATE TABLE IF NOT EXISTS policy_sets (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  layer TEXT NOT NULL DEFAULT 'tool',
  name TEXT NOT NULL,
  description TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_by TEXT,
  owner_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS policy_set_versions (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  policy_set_id TEXT NOT NULL REFERENCES policy_sets(id) ON DELETE CASCADE,
  layer TEXT NOT NULL DEFAULT 'tool',
  revision INT NOT NULL,
  rules JSONB NOT NULL DEFAULT '{"rules":[]}'::jsonb,
  note TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_by TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS policy_bindings (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  layer TEXT NOT NULL DEFAULT 'tool',
  policy_set_id TEXT NOT NULL REFERENCES policy_sets(id) ON DELETE CASCADE,
  target_kind TEXT NOT NULL,
  target_id TEXT NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT true,
  pinned_revision INT,
  created_by TEXT,
  owner_id TEXT,
  target_detail TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE policy_decisions
  ADD COLUMN IF NOT EXISTS policy_set_id TEXT,
  ADD COLUMN IF NOT EXISTS policy_set_version INT,
  ADD COLUMN IF NOT EXISTS policy_set_name TEXT,
  ADD COLUMN IF NOT EXISTS binding_id TEXT,
  ADD COLUMN IF NOT EXISTS binding_target_kind TEXT,
  ADD COLUMN IF NOT EXISTS binding_target_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS policy_set_versions_revision
  ON policy_set_versions(policy_set_id, revision);
CREATE INDEX IF NOT EXISTS policy_set_versions_active
  ON policy_set_versions(policy_set_id, state, revision DESC);
DROP INDEX IF EXISTS policy_bindings_target_layer;
ALTER TABLE policy_sets ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE policy_bindings
  ADD COLUMN IF NOT EXISTS owner_id TEXT,
  ADD COLUMN IF NOT EXISTS target_detail TEXT;
ALTER TABLE policy_decisions
  ADD COLUMN IF NOT EXISTS binding_target_detail TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS policy_bindings_target_unique
  ON policy_bindings(tenant_id, layer, target_kind, target_id, COALESCE(target_detail, ''));
CREATE INDEX IF NOT EXISTS policy_bindings_tenant_layer
  ON policy_bindings(tenant_id, layer, enabled);
"""


class PolicyError(Exception):
    pass


def _layer(layer):
    layer = str(layer or DEFAULT_LAYER)
    if layer not in LAYERS:
        raise PolicyError("layer must be one of " + ", ".join(LAYERS))
    return layer


def _normalize_condition(cond):
    if not isinstance(cond, dict):
        return cond
    if not cond:
        raise PolicyError("condition object must not be empty")
    for op, value in cond.items():
        if op not in CONDITION_OPS:
            raise PolicyError("unknown condition operator: " + str(op))
        if op in ("in", "not_in") and not isinstance(value, list):
            raise PolicyError(op + " requires a list")
        if op in ("gte", "lte", "gt", "lt") and not isinstance(
                value, (int, float)):
            raise PolicyError(op + " requires a number")
        if op == "exists" and not isinstance(value, bool):
            raise PolicyError("exists requires true|false")
    return dict(cond)


def normalize_rules(rules, max_rules=200, max_list_items=50):
    """Accept a list of rules or {"rules": [...]}; reject unknown shapes."""
    if isinstance(rules, dict):
        rules = rules.get("rules", [])
    if not isinstance(rules, list) or len(rules) > int(max_rules):
        raise PolicyError("rules must be a list of at most %d entries" % int(max_rules))
    out = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise PolicyError("rule %d must be an object" % index)
        effect = str(rule.get("effect") or "").lower()
        if effect not in EFFECTS:
            raise PolicyError("rule %d effect must be deny|require_approval|allow"
                              % index)
        normalized = {"effect": effect,
                      "reason": str(rule.get("reason") or "")[:500]}
        if rule.get("id"):
            normalized["id"] = str(rule["id"])[:80]
        for key in ("actions", "tools", "roles"):
            value = rule.get(key)
            if value is None:
                continue
            if not isinstance(value, list):
                raise PolicyError("rule %d %s must be a list" % (index, key))
            normalized[key] = [str(item) for item in value][:int(max_list_items)]
        when = rule.get("when")
        if when is not None:
            if not isinstance(when, dict) or len(when) > 50:
                raise PolicyError("rule %d when must be an object (<=50 fields)"
                                  % index)
            normalized["when"] = {
                str(field): _normalize_condition(cond)
                for field, cond in when.items()}
        out.append(normalized)
    return {"rules": out}


def _lookup(env, path):
    current = env
    for part in str(path).split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _condition(value, cond):
    if not isinstance(cond, dict):
        if isinstance(cond, list):
            return value is not _MISSING and value in cond
        return value is not _MISSING and value == cond
    for op, expected in cond.items():
        if op == "exists":
            if (value is not _MISSING) is not expected:
                return False
            continue
        if value is _MISSING:
            return False
        if op == "eq" and value != expected:
            return False
        if op == "in":
            if isinstance(value, list):
                if not any(item in expected for item in value):
                    return False
            elif value not in expected:
                return False
        if op == "not_in":
            if isinstance(value, list):
                if any(item in expected for item in value):
                    return False
            elif value in expected:
                return False
        if op == "prefix":
            if not str(value).startswith(str(expected)):
                return False
        if op == "suffix":
            if not str(value).endswith(str(expected)):
                return False
        if op in ("gte", "lte", "gt", "lt"):
            try:
                left, right = float(value), float(expected)
            except (TypeError, ValueError):
                return False
            if op == "gte" and not left >= right:
                return False
            if op == "lte" and not left <= right:
                return False
            if op == "gt" and not left > right:
                return False
            if op == "lt" and not left < right:
                return False
    return True


def _match(rule, action, resource, subject, env):
    actions = rule.get("actions")
    if actions and action not in actions:
        return False
    tools = rule.get("tools")
    kind = str((resource or {}).get("kind") or "")
    if tools and "*" not in tools and kind not in tools:
        return False
    roles = rule.get("roles")
    subject_roles = subject.get("roles") or []
    if roles and not any(role in roles for role in subject_roles):
        return False
    for field, cond in (rule.get("when") or {}).items():
        if not _condition(_lookup(env, field), cond):
            return False
    return True


def evaluate_rules(rules, *, action, resource, subject, context=None):
    """Pure precedence: deny > require_approval > allow; first match per class."""
    normalized = normalize_rules(rules or [])
    env = {"action": action, "resource": resource or {},
           "subject": subject or {}, "context": context or {}}
    matches = [rule for rule in normalized["rules"]
               if _match(rule, action, resource, subject, env)]
    for effect in ("deny", "require_approval", "allow"):
        for rule in matches:
            if rule["effect"] == effect:
                return {"decision": effect.upper(),
                        "reason": rule.get("reason") or effect,
                        "rule_id": rule.get("id"),
                        "effect": effect}
    return None


def _normalize_layer_rules(layer, rules, max_rules=200, max_list_items=50):
    layer = _layer(layer)
    normalized = normalize_rules(rules, max_rules=max_rules,
                                 max_list_items=max_list_items)
    if layer == "app":
        for rule in normalized["rules"]:
            if rule["effect"] == "require_approval":
                raise PolicyError(
                    "app layer supports allow|deny only; approval needs a "
                    "separate protocol and is not implemented")
    return normalized


def context_sha(context):
    raw = json.dumps(context or {}, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class PolicyStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def _rule_limits(self):
        from . import limits
        values = limits.resolve(self.ledger, keys=[
            'policy_rules_max', 'policy_list_items_max'])
        return (values.get('policy_rules_max', 200),
                values.get('policy_list_items_max', 50))

    def _normalize(self, layer, rules):
        max_rules, max_items = self._rule_limits()
        return _normalize_layer_rules(layer, rules, max_rules, max_items)

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-policy-schema'))")
            for statement in SCHEMA.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)
            for statement in MIGRATE.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)
            tenancy.ensure_columns(con, POLICY_TABLES)
            tenancy.enable_rls(con)
            tenancy.ensure_app_role(con)

    def active(self, tenant_id, layer=DEFAULT_LAYER):
        layer = _layer(layer)
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT id,revision,rules,note,created_at
                     FROM policy_versions
                    WHERE tenant_id=:t AND layer=:l AND state='ACTIVE'
                    ORDER BY revision DESC LIMIT 1""", t=tenant_id, l=layer)
        if not rows:
            return None
        row = rows[0]
        rules = row[2]
        if isinstance(rules, str):
            rules = json.loads(rules)
        return {"id": row[0], "revision": row[1], "rules": rules,
                "note": row[3], "created_at": row[4], "layer": layer}

    def list_versions(self, tenant_id, layer=None, limit=100):
        with self.ledger._tx(privileged=True) as con:
            if layer:
                rows = con.run(
                    """SELECT id,revision,state,note,created_by,created_at,rules,layer
                         FROM policy_versions
                        WHERE tenant_id=:t AND layer=:l
                        ORDER BY revision DESC LIMIT :n""",
                    t=tenant_id, n=min(int(limit), 200), l=_layer(layer))
            else:
                rows = con.run(
                    """SELECT id,revision,state,note,created_by,created_at,rules,layer
                         FROM policy_versions WHERE tenant_id=:t
                        ORDER BY layer, revision DESC LIMIT :n""",
                    t=tenant_id, n=min(int(limit), 200))
        return [{"id": r[0], "revision": r[1], "state": r[2], "note": r[3],
                 "created_by": r[4], "created_at": r[5],
                 "rules": (json.loads(r[6]) if isinstance(r[6], str) else r[6]),
                 "layer": r[7]} for r in rows]

    def create_version(self, tenant_id, rules, note, created_by,
                       layer=DEFAULT_LAYER):
        layer = _layer(layer)
        normalized = self._normalize(layer, rules)
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy:" + str(tenant_id) + ":" + layer)
            current = con.run(
                """SELECT max(revision) FROM policy_versions
                    WHERE tenant_id=:t AND layer=:l""",
                t=tenant_id, l=layer)[0][0]
            revision = int(current or 0) + 1
            con.run("""UPDATE policy_versions SET state='ARCHIVED'
                        WHERE tenant_id=:t AND layer=:l AND state='ACTIVE'""",
                    t=tenant_id, l=layer)
            version_id = "policy-" + uuid.uuid4().hex[:20]
            con.run(
                """INSERT INTO policy_versions(
                       id,tenant_id,layer,revision,rules,note,state,created_by)
                   VALUES(:i,:t,:l,:r,(:rules)::jsonb,:n,'ACTIVE',:a)""",
                i=version_id, t=tenant_id, l=layer, r=revision,
                rules=json.dumps(normalized, ensure_ascii=False),
                n=str(note or "")[:500], a=created_by)
        return {"id": version_id, "revision": revision, "state": "ACTIVE",
                "rules": normalized, "note": note, "layer": layer}

    def list_policy_sets(self, tenant_id, layer=None, owner_id=None):
        where = " WHERE s.tenant_id=:t"
        params = {"t": tenant_id}
        if layer:
            where += " AND s.layer=:l"
            params["l"] = _layer(layer)
        if owner_id is not None:
            where += " AND s.owner_id=:o"
            params["o"] = owner_id
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT s.id,s.tenant_id,s.layer,s.name,s.description,s.state,
                          s.created_by,s.created_at,
                          (SELECT count(*) FROM policy_bindings b
                            WHERE b.policy_set_id=s.id) AS binding_count,
                          s.owner_id
                     FROM policy_sets s""" + where +
                " ORDER BY s.created_at DESC", **params)
            vrows = con.run(
                """SELECT v.policy_set_id,v.id,v.revision,v.state,v.note,
                          v.created_by,v.created_at,v.rules
                     FROM policy_set_versions v JOIN policy_sets s ON s.id=v.policy_set_id""" +
                where + " ORDER BY v.policy_set_id, v.revision DESC", **params)
        versions = {}
        for r in vrows:
            rules = r[7]
            if isinstance(rules, str):
                rules = json.loads(rules)
            versions.setdefault(r[0], []).append({
                "id": r[1], "revision": r[2], "state": r[3],
                "note": r[4], "created_by": r[5], "created_at": r[6],
                "rules": rules})
        out = []
        for r in rows:
            vs = versions.get(r[0], [])
            active = next((v for v in vs if v["state"] == "ACTIVE"), None)
            out.append({"id": r[0], "tenant_id": r[1], "layer": r[2],
                        "name": r[3], "description": r[4] or "",
                        "state": r[5], "created_by": r[6], "created_at": r[7],
                        "binding_count": int(r[8] or 0), "owner_id": r[9],
                        "active": active, "versions": vs})
        return out

    def get_policy_set(self, tenant_id, set_id):
        for item in self.list_policy_sets(tenant_id):
            if item["id"] == set_id:
                return item
        return None

    def create_policy_set(self, tenant_id, layer, name, description, rules,
                          note, created_by, owner_id=None):
        layer = _layer(layer)
        name = str(name or "").strip()
        if not name or len(name.encode("utf-8")) > 120:
            raise PolicyError("policy set name required (<=120 bytes)")
        normalized = self._normalize(layer, rules)
        set_id = "pset-" + uuid.uuid4().hex[:20]
        version_id = "psv-" + uuid.uuid4().hex[:20]
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy-set:" + str(tenant_id) + ":" + layer)
            con.run(
                """INSERT INTO policy_sets(
                       id,tenant_id,layer,name,description,state,created_by,owner_id)
                   VALUES(:i,:t,:l,:n,:d,'ACTIVE',:a,:o)""",
                i=set_id, t=tenant_id, l=layer, n=name,
                d=str(description or "")[:500], a=created_by, o=owner_id)
            con.run(
                """INSERT INTO policy_set_versions(
                       id,tenant_id,policy_set_id,layer,revision,rules,note,
                       state,created_by)
                   VALUES(:i,:t,:s,:l,1,(:rules)::jsonb,:note,'ACTIVE',:a)""",
                i=version_id, t=tenant_id, s=set_id, l=layer,
                rules=json.dumps(normalized, ensure_ascii=False),
                note=str(note or "")[:500], a=created_by)
        return self.get_policy_set(tenant_id, set_id)

    def create_policy_set_version(self, tenant_id, set_id, rules, note,
                                  created_by):
        version_id = "psv-" + uuid.uuid4().hex[:20]
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy-set:" + str(tenant_id) + ":" + str(set_id))
            rows = con.run(
                """SELECT layer FROM policy_sets
                    WHERE id=:i AND tenant_id=:t""", i=set_id, t=tenant_id)
            if not rows:
                raise PolicyError("policy set not found")
            layer = rows[0][0]
            normalized = self._normalize(layer, rules)
            current = con.run(
                """SELECT max(revision) FROM policy_set_versions
                    WHERE policy_set_id=:s AND tenant_id=:t""",
                s=set_id, t=tenant_id)[0][0]
            revision = int(current or 0) + 1
            con.run(
                """UPDATE policy_set_versions SET state='ARCHIVED'
                    WHERE policy_set_id=:s AND tenant_id=:t AND state='ACTIVE'""",
                s=set_id, t=tenant_id)
            con.run(
                """INSERT INTO policy_set_versions(
                       id,tenant_id,policy_set_id,layer,revision,rules,note,
                       state,created_by)
                   VALUES(:i,:t,:s,:l,:r,(:rules)::jsonb,:note,'ACTIVE',:a)""",
                i=version_id, t=tenant_id, s=set_id, l=layer, r=revision,
                rules=json.dumps(normalized, ensure_ascii=False),
                note=str(note or "")[:500], a=created_by)
        return {"id": version_id, "policy_set_id": set_id, "layer": layer,
                "revision": revision, "state": "ACTIVE", "rules": normalized,
                "note": note}

    def activate_policy_set_version(self, tenant_id, set_id, revision):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy-set:" + str(tenant_id) + ":" + str(set_id))
            rows = con.run(
                """SELECT layer FROM policy_sets
                    WHERE id=:i AND tenant_id=:t""", i=set_id, t=tenant_id)
            if not rows:
                raise PolicyError("policy set not found")
            layer = rows[0][0]
            target = con.run(
                """SELECT 1 FROM policy_set_versions
                    WHERE policy_set_id=:s AND tenant_id=:t AND revision=:r""",
                s=set_id, t=tenant_id, r=int(revision))
            if not target:
                raise PolicyError("policy set version not found")
            con.run(
                """UPDATE policy_set_versions SET state='ARCHIVED'
                    WHERE policy_set_id=:s AND tenant_id=:t AND state='ACTIVE'""",
                s=set_id, t=tenant_id)
            con.run(
                """UPDATE policy_set_versions SET state='ACTIVE'
                    WHERE policy_set_id=:s AND tenant_id=:t AND revision=:r""",
                s=set_id, t=tenant_id, r=int(revision))
        return {"policy_set_id": set_id, "revision": int(revision),
                "state": "ACTIVE", "layer": layer}

    def delete_policy_set(self, tenant_id, set_id):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy-set:" + str(tenant_id) + ":" + str(set_id))
            rows = con.run(
                """SELECT 1 FROM policy_sets WHERE id=:i AND tenant_id=:t""",
                i=set_id, t=tenant_id)
            if not rows:
                raise PolicyError("policy set not found")
            bound = con.run(
                """SELECT count(*) FROM policy_bindings
                    WHERE policy_set_id=:i AND tenant_id=:t""",
                i=set_id, t=tenant_id)[0][0]
            if int(bound or 0) > 0:
                raise PolicyError("policy set is bound to resources; unbind it first")
            con.run("DELETE FROM policy_set_versions WHERE policy_set_id=:i AND tenant_id=:t",
                    i=set_id, t=tenant_id)
            con.run("DELETE FROM policy_sets WHERE id=:i AND tenant_id=:t",
                    i=set_id, t=tenant_id)
        return {"id": set_id, "deleted": True}

    def update_policy_set(self, tenant_id, set_id, name=None, description=None):
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT name,description FROM policy_sets
                    WHERE id=:i AND tenant_id=:t""", i=set_id, t=tenant_id)
            if not rows:
                raise PolicyError("policy set not found")
            new_name = rows[0][0] if name is None else str(name or "").strip()
            if not new_name or len(new_name.encode("utf-8")) > 120:
                raise PolicyError("policy set name required (<=120 bytes)")
            new_desc = rows[0][1] if description is None else str(description or "")[:500]
            con.run(
                """UPDATE policy_sets SET name=:n,description=:d
                    WHERE id=:i AND tenant_id=:t""",
                n=new_name, d=new_desc, i=set_id, t=tenant_id)
        return self.get_policy_set(tenant_id, set_id)

    def current_binding(self, tenant_id, binding_id):
        """Return (policy_set_id, effective_revision) for a live binding."""
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT b.policy_set_id,
                          COALESCE(b.pinned_revision,
                            (SELECT revision FROM policy_set_versions
                              WHERE policy_set_id=b.policy_set_id AND state='ACTIVE'
                              ORDER BY revision DESC LIMIT 1)) AS revision
                     FROM policy_bindings b JOIN policy_sets s ON s.id=b.policy_set_id
                    WHERE b.id=:i AND b.tenant_id=:t AND b.enabled
                      AND s.state='ACTIVE'""",
                i=binding_id, t=tenant_id)
        if not rows or rows[0][1] is None:
            return None
        return rows[0][0], rows[0][1]

    def list_bindings(self, tenant_id, layer=None):
        where = " WHERE b.tenant_id=:t"
        params = {"t": tenant_id}
        if layer:
            where += " AND b.layer=:l"
            params["l"] = _layer(layer)
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT b.id,b.tenant_id,b.layer,b.policy_set_id,s.name,
                          b.target_kind,b.target_id,b.enabled,b.pinned_revision,
                          b.created_by,b.created_at,
                          (SELECT revision FROM policy_set_versions v
                            WHERE v.policy_set_id=s.id AND v.state='ACTIVE'
                            ORDER BY revision DESC LIMIT 1) AS active_revision,
                          b.owner_id,b.target_detail
                     FROM policy_bindings b JOIN policy_sets s ON s.id=b.policy_set_id""" +
                where + " ORDER BY b.created_at DESC", **params)
        out = []
        for r in rows:
            pinned = r[8]
            active_rev = r[11]
            out.append({"id": r[0], "tenant_id": r[1], "layer": r[2],
                        "policy_set_id": r[3], "policy_set_name": r[4],
                        "target_kind": r[5], "target_id": r[6],
                        "enabled": bool(r[7]), "pinned_revision": pinned,
                        "created_by": r[9], "created_at": r[10],
                        "active_revision": active_rev,
                        "effective_revision": pinned if pinned is not None else active_rev,
                        "owner_id": r[12], "target_detail": r[13]})
        return out

    def bind_policy(self, tenant_id, layer, policy_set_id, target_kind,
                    target_id, pinned_revision=None, created_by=None,
                    owner_id=None, target_detail=None):
        layer = _layer(layer)
        target_kind = str(target_kind or "")
        if target_kind not in TARGET_KINDS:
            raise PolicyError("target_kind must be one of " + ", ".join(TARGET_KINDS))
        target_id = str(target_id or "").strip()
        if not target_id or len(target_id) > 200:
            raise PolicyError("target_id required (<=200 chars)")
        target_detail = str(target_detail or "").strip() or None
        if target_detail and target_kind != "mcp":
            raise PolicyError("target_detail is only supported for mcp targets")
        if target_detail and len(target_detail) > 120:
            raise PolicyError("target_detail must be <=120 chars")
        pinned = None
        if pinned_revision is not None and pinned_revision != "":
            try:
                pinned = int(pinned_revision)
            except (TypeError, ValueError):
                raise PolicyError("pinned_revision must be an integer")
        binding_id = "pbind-" + uuid.uuid4().hex[:20]
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy-bind:" + str(tenant_id) + ":" + layer + ":" + target_kind + ":" + target_id)
            sets = con.run(
                """SELECT 1 FROM policy_sets
                    WHERE id=:i AND tenant_id=:t AND layer=:l AND state='ACTIVE'""",
                i=policy_set_id, t=tenant_id, l=layer)
            if not sets:
                raise PolicyError("policy set not found in this layer")
            if pinned is not None:
                exists = con.run(
                    """SELECT 1 FROM policy_set_versions
                        WHERE policy_set_id=:s AND tenant_id=:t AND revision=:r""",
                    s=policy_set_id, t=tenant_id, r=pinned)
                if not exists:
                    raise PolicyError("policy set revision not found")
            con.run(
                """DELETE FROM policy_bindings
                    WHERE tenant_id=:t AND layer=:l AND target_kind=:k AND target_id=:i
                      AND COALESCE(target_detail,'')=:d""",
                t=tenant_id, l=layer, k=target_kind, i=target_id,
                d=target_detail or "")
            con.run(
                """INSERT INTO policy_bindings(
                       id,tenant_id,layer,policy_set_id,target_kind,target_id,
                       enabled,pinned_revision,created_by,owner_id,target_detail)
                   VALUES(:id,:t,:l,:s,:k,:i,true,:r,:a,:o,:d)""",
                id=binding_id, t=tenant_id, l=layer, s=policy_set_id,
                k=target_kind, i=target_id, r=pinned, a=created_by,
                o=owner_id, d=target_detail)
        return {"id": binding_id, "tenant_id": tenant_id, "layer": layer,
                "policy_set_id": policy_set_id, "target_kind": target_kind,
                "target_id": target_id, "enabled": True,
                "pinned_revision": pinned, "owner_id": owner_id,
                "target_detail": target_detail}

    def get_binding_for_target(self, tenant_id, layer, target_kind, target_id,
                               target_detail=None):
        detail = str(target_detail or "").strip() or None
        for item in self.list_bindings(tenant_id, layer):
            if (item["target_kind"] == target_kind and
                    item["target_id"] == target_id and
                    (item.get("target_detail") or None) == detail):
                return item
        return None

    def unbind_policy(self, tenant_id, binding_id):
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """DELETE FROM policy_bindings WHERE id=:i AND tenant_id=:t RETURNING id""",
                i=binding_id, t=tenant_id)
            if not rows:
                raise PolicyError("binding not found")
        return {"id": binding_id, "deleted": True}

    @staticmethod
    def _binding_matches(target_kind, target_id, subject, resource,
                         target_detail=None):
        target = str(target_id or "")
        subject = subject or {}
        resource = resource or {}
        if target_kind == "workspace":
            return target in (str(subject.get("owner_id") or ""),
                              str(subject.get("workspace_id") or ""))
        if target_kind == "agent":
            return str(subject.get("agent_id") or "") == target
        if target_kind == "runtime":
            return target in (str(subject.get("deployment_id") or ""),
                              str(resource.get("deployment_id") or ""))
        if target_kind == "application":
            return str(subject.get("application_id") or "") == target
        if target_kind == "mcp":
            if str(resource.get("kind") or "") != "mcp":
                return False
            if target not in (str(resource.get("server_id") or ""),
                              str(resource.get("mcp_server_id") or ""),
                              str(resource.get("server") or "")):
                return False
            if target_detail and str(resource.get("tool") or "") != str(target_detail):
                return False
            return True
        return False

    def bound_policies(self, tenant_id, layer, subject, resource):
        if self.ledger is None:
            return []
        layer = _layer(layer)
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT b.id,b.target_kind,b.target_id,s.id,s.name,s.layer,
                          v.revision,v.rules,b.target_detail
                     FROM policy_bindings b
                     JOIN policy_sets s ON s.id=b.policy_set_id
                       AND s.tenant_id=b.tenant_id AND s.layer=b.layer
                       AND s.state='ACTIVE'
                     JOIN policy_set_versions v ON v.policy_set_id=s.id
                       AND v.revision = COALESCE(b.pinned_revision,
                           (SELECT revision FROM policy_set_versions
                             WHERE policy_set_id=s.id AND state='ACTIVE'
                             ORDER BY revision DESC LIMIT 1))
                    WHERE b.tenant_id=:t AND b.layer=:l AND b.enabled""",
                t=tenant_id, l=layer)
        out = []
        for r in rows:
            if not self._binding_matches(r[1], r[2], subject, resource, r[8]):
                continue
            rules = r[7]
            if isinstance(rules, str):
                rules = json.loads(rules)
            out.append({"binding_id": r[0], "target_kind": r[1],
                        "target_id": r[2], "set_id": r[3], "name": r[4],
                        "layer": r[5], "revision": r[6], "rules": rules,
                        "target_detail": r[8]})
        out.sort(key=lambda item: (-TARGET_PRIORITY.get(item["target_kind"], 0),
                                   item["target_kind"], item["target_id"],
                                   0 if item.get("target_detail") else 1,
                                   str(item.get("target_detail") or ""),
                                   item["binding_id"]))
        return out

    def activate(self, tenant_id, revision, layer=DEFAULT_LAYER):
        layer = _layer(layer)
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="policy:" + str(tenant_id) + ":" + layer)
            rows = con.run(
                """SELECT id FROM policy_versions
                    WHERE tenant_id=:t AND layer=:l AND revision=:r""",
                t=tenant_id, l=layer, r=int(revision))
            if not rows:
                raise PolicyError("policy version not found")
            con.run("""UPDATE policy_versions SET state='ARCHIVED'
                        WHERE tenant_id=:t AND layer=:l AND state='ACTIVE'""",
                    t=tenant_id, l=layer)
            con.run("""UPDATE policy_versions SET state='ACTIVE'
                        WHERE tenant_id=:t AND layer=:l AND revision=:r""",
                    t=tenant_id, l=layer, r=int(revision))
        return {"revision": int(revision), "state": "ACTIVE", "layer": layer}

    def active_pair(self, tenant_id, layer):
        """Read both version chains in a single PostgreSQL statement."""
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT DISTINCT ON (tenant_id) tenant_id,revision,rules
                     FROM policy_versions
                    WHERE tenant_id IN (:tenant,:platform) AND layer=:layer
                      AND state='ACTIVE'
                    ORDER BY tenant_id,revision DESC""",
                tenant=tenant_id, platform=PLATFORM_POLICY_KEY, layer=_layer(layer))
        active = {key: {"revision": rev, "rules": rules}
                  for key, rev, rules in rows}
        return active.get(PLATFORM_POLICY_KEY, {}), active.get(tenant_id, {})

    def revisions(self, tenant_id, layer):
        platform, tenant = self.active_pair(tenant_id, layer)
        return platform.get("revision"), tenant.get("revision")

    @staticmethod
    def _rule_count(rules):
        if isinstance(rules, dict):
            rules = rules.get("rules", [])
        return len(rules) if isinstance(rules, list) else 0

    def evaluate(self, tenant_id, *, action, resource, subject,
                 context=None, legacy_approval=False, layer=DEFAULT_LAYER,
                 include_trace=False):
        layer = _layer(layer)
        platform, tenant = self.active_pair(tenant_id, layer)
        versions = {"policy_version": tenant.get("revision"),
                    "platform_policy_version": platform.get("revision"),
                    "layer": layer}
        trace = []
        selected = None
        scope = None
        tenant_match = None
        binding_winner = None

        def finish(payload):
            if include_trace:
                payload["trace"] = trace
            return payload

        # Platform wins equal decisions to keep audit attribution deterministic.
        for name, policy in (("platform", platform), ("tenant", tenant)):
            rules = policy.get("rules")
            if isinstance(rules, str):
                rules = json.loads(rules)
            match = evaluate_rules(rules, action=action, resource=resource,
                                   subject=subject, context=context)
            trace.append({"source": name, "revision": policy.get("revision"),
                          "rule_count": self._rule_count(rules),
                          "match": match})
            if name == "tenant":
                tenant_match = match
            if match and (selected is None or
                          EFFECTS.index(match["effect"]) < EFFECTS.index(selected["effect"])):
                selected, scope = match, name
        # Resource-bound policy sets add stricter rules on top of guardrails.
        for bp in self.bound_policies(tenant_id, layer, subject, resource):
            match = evaluate_rules(bp["rules"], action=action, resource=resource,
                                   subject=subject, context=context)
            trace.append({"source": "binding",
                          "binding_id": bp["binding_id"],
                          "target_kind": bp["target_kind"],
                          "target_id": bp["target_id"],
                          "target_detail": bp.get("target_detail"),
                          "policy_set_id": bp["set_id"],
                          "policy_set_name": bp["name"],
                          "revision": bp["revision"],
                          "rule_count": self._rule_count(bp["rules"]),
                          "match": match})
            if not match:
                continue
            if selected is None or (
                    EFFECTS.index(match["effect"]) < EFFECTS.index(selected["effect"])):
                selected = match
                scope = "binding:" + bp["target_kind"]
                binding_winner = bp
        if binding_winner and selected and (
                selected["effect"] != "allow" or not legacy_approval):
            return finish(dict(
                versions, decision=selected["decision"],
                reason=selected["reason"], rule_id=selected["rule_id"],
                source="policy", policy_scope=scope,
                policy_set_id=binding_winner["set_id"],
                policy_set_version=binding_winner["revision"],
                policy_set_name=binding_winner["name"],
                binding_id=binding_winner["binding_id"],
                binding_target_kind=binding_winner["target_kind"],
                binding_target_id=binding_winner["target_id"],
                binding_target_detail=binding_winner.get("target_detail")))
        if selected and (selected["effect"] != "allow" or tenant_match or not legacy_approval):
            return finish(dict(versions, decision=selected["decision"],
                               reason=selected["reason"], rule_id=selected["rule_id"],
                               source="policy", policy_scope=scope))
        if legacy_approval:
            return finish(dict(versions, decision="REQUIRE_APPROVAL", rule_id=None,
                               reason="tool requires approval (agent or tool version setting)",
                               source="legacy", policy_scope=None))
        return finish(dict(versions, decision="ALLOW", reason="no policy rule matched",
                           rule_id=None, source="default", policy_scope=None))

    def record_decision(self, *, tenant_id, owner_id, job_id, subject, resource,
                        action, context, decision, reason, policy_version,
                        rule_id=None, approval_id=None, decision_id=None,
                        layer=DEFAULT_LAYER, platform_policy_version=None,
                        policy_scope=None, policy_set_id=None,
                        policy_set_version=None, policy_set_name=None,
                        binding_id=None, binding_target_kind=None,
                        binding_target_id=None, binding_target_detail=None,
                        connection=None):
        layer = _layer(layer)
        decision_id = decision_id or "decision-" + uuid.uuid4().hex[:20]
        with (nullcontext(connection) if connection is not None
              else self.ledger._tx(privileged=True)) as con:
            con.run(
                """INSERT INTO policy_decisions(
                       id,tenant_id,layer,owner_id,job_id,subject,resource,action,
                       context_sha,decision,reason,policy_version,rule_id,
                       approval_id,platform_policy_version,policy_scope,
                       policy_set_id,policy_set_version,policy_set_name,
                       binding_id,binding_target_kind,binding_target_id,
                       binding_target_detail)
                   VALUES(:i,:t,:lay,:o,:j,(:s)::jsonb,(:r)::jsonb,:a,:h,:d,
                          :why,:v,:rule,:ap,:pv,:scope,:ps,:psv,:psn,:bi,:btk,:bti,:btd)""",
                i=decision_id, t=tenant_id, lay=layer, o=owner_id, j=job_id,
                s=json.dumps(subject or {}, ensure_ascii=False, default=str),
                r=json.dumps(resource or {}, ensure_ascii=False, default=str),
                a=action, h=context_sha(context), d=decision,
                why=str(reason or "")[:500], v=policy_version,
                rule=rule_id, ap=approval_id, pv=platform_policy_version,
                scope=policy_scope, ps=policy_set_id, psv=policy_set_version,
                psn=policy_set_name, bi=binding_id, btk=binding_target_kind,
                bti=binding_target_id, btd=binding_target_detail)
        return decision_id

    def recent_decisions(self, tenant_id, limit=50, layer=None, owner_id=None):
        where = " WHERE tenant_id=:t"
        params = {"t": tenant_id, "n": min(int(limit), 200)}
        if layer:
            where += " AND layer=:l"
            params["l"] = _layer(layer)
        if owner_id is not None:
            where += " AND owner_id=:o"
            params["o"] = owner_id
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT id,owner_id,job_id,resource,action,context_sha,
                          decision,reason,policy_version,rule_id,approval_id,
                          created_at,layer,platform_policy_version,policy_scope,
                          policy_set_id,policy_set_version,policy_set_name,
                          binding_id,binding_target_kind,binding_target_id,
                          binding_target_detail
                     FROM policy_decisions""" + where +
                " ORDER BY created_at DESC LIMIT :n", **params)
        return [{"id": r[0], "owner_id": r[1], "job_id": r[2],
                 "resource": (json.loads(r[3]) if isinstance(r[3], str) else r[3]),
                 "action": r[4], "context_sha": r[5], "decision": r[6],
                 "reason": r[7], "policy_version": r[8], "rule_id": r[9],
                 "approval_id": r[10], "created_at": r[11],
                 "layer": r[12], "platform_policy_version": r[13],
                 "policy_scope": r[14], "policy_set_id": r[15],
                 "policy_set_version": r[16], "policy_set_name": r[17],
                 "binding_id": r[18], "binding_target_kind": r[19],
                 "binding_target_id": r[20], "binding_target_detail": r[21]} for r in rows]
