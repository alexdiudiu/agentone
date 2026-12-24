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

POLICY_TABLES = ("policy_versions", "policy_decisions")
LAYERS = ("loop", "tool", "app")
DEFAULT_LAYER = "tool"
# Reserved storage key, outside the API-generated tenant ID namespace.
PLATFORM_POLICY_KEY = "@platform"
EFFECTS = ("deny", "require_approval", "allow")
CONDITION_OPS = ("eq", "in", "not_in", "prefix", "suffix",
                 "gte", "lte", "gt", "lt", "exists")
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


def normalize_rules(rules):
    """Accept a list of rules or {"rules": [...]}; reject unknown shapes."""
    if isinstance(rules, dict):
        rules = rules.get("rules", [])
    if not isinstance(rules, list) or len(rules) > 200:
        raise PolicyError("rules must be a list of at most 200 entries")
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
            normalized[key] = [str(item) for item in value][:50]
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


def context_sha(context):
    raw = json.dumps(context or {}, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class PolicyStore:
    def __init__(self, ledger):
        self.ledger = ledger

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
        normalized = normalize_rules(rules)
        if layer == "app":
            for rule in normalized["rules"]:
                if rule["effect"] == "require_approval":
                    raise PolicyError(
                        "app layer supports allow|deny only; approval needs a "
                        "separate protocol and is not implemented")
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

    def evaluate(self, tenant_id, *, action, resource, subject,
                 context=None, legacy_approval=False, layer=DEFAULT_LAYER):
        layer = _layer(layer)
        platform, tenant = self.active_pair(tenant_id, layer)
        versions = {"policy_version": tenant.get("revision"),
                    "platform_policy_version": platform.get("revision"),
                    "layer": layer}
        selected = None
        scope = None
        tenant_match = None
        # Platform wins equal decisions to keep audit attribution deterministic.
        for name, policy in (("platform", platform), ("tenant", tenant)):
            rules = policy.get("rules")
            if isinstance(rules, str):
                rules = json.loads(rules)
            match = evaluate_rules(rules, action=action, resource=resource,
                                   subject=subject, context=context)
            if name == "tenant":
                tenant_match = match
            if match and (selected is None or
                          EFFECTS.index(match["effect"]) < EFFECTS.index(selected["effect"])):
                selected, scope = match, name
        if selected and (selected["effect"] != "allow" or tenant_match or not legacy_approval):
            return dict(versions, decision=selected["decision"],
                        reason=selected["reason"], rule_id=selected["rule_id"],
                        source="policy", policy_scope=scope)
        if legacy_approval:
            return dict(versions, decision="REQUIRE_APPROVAL", rule_id=None,
                        reason="tool requires approval (agent or tool version setting)",
                        source="legacy", policy_scope=None)
        return dict(versions, decision="ALLOW", reason="no policy rule matched",
                    rule_id=None, source="default", policy_scope=None)

    def record_decision(self, *, tenant_id, owner_id, job_id, subject, resource,
                        action, context, decision, reason, policy_version,
                        rule_id=None, approval_id=None, decision_id=None,
                        layer=DEFAULT_LAYER, platform_policy_version=None,
                        policy_scope=None, connection=None):
        layer = _layer(layer)
        decision_id = decision_id or "decision-" + uuid.uuid4().hex[:20]
        with (nullcontext(connection) if connection is not None
              else self.ledger._tx(privileged=True)) as con:
            con.run(
                """INSERT INTO policy_decisions(
                       id,tenant_id,layer,owner_id,job_id,subject,resource,action,
                       context_sha,decision,reason,policy_version,rule_id,
                       approval_id,platform_policy_version,policy_scope)
                   VALUES(:i,:t,:lay,:o,:j,(:s)::jsonb,(:r)::jsonb,:a,:h,:d,
                          :why,:v,:rule,:ap,:pv,:scope)""",
                i=decision_id, t=tenant_id, lay=layer, o=owner_id, j=job_id,
                s=json.dumps(subject or {}, ensure_ascii=False, default=str),
                r=json.dumps(resource or {}, ensure_ascii=False, default=str),
                a=action, h=context_sha(context), d=decision,
                why=str(reason or "")[:500], v=policy_version,
                rule=rule_id, ap=approval_id, pv=platform_policy_version,
                scope=policy_scope)
        return decision_id

    def recent_decisions(self, tenant_id, limit=50, layer=None):
        with self.ledger._tx(privileged=True) as con:
            if layer:
                rows = con.run(
                    """SELECT id,owner_id,job_id,resource,action,context_sha,
                              decision,reason,policy_version,rule_id,approval_id,
                              created_at,layer,platform_policy_version,policy_scope
                         FROM policy_decisions
                        WHERE tenant_id=:t AND layer=:l
                        ORDER BY created_at DESC LIMIT :n""",
                    t=tenant_id, n=min(int(limit), 200), l=_layer(layer))
            else:
                rows = con.run(
                    """SELECT id,owner_id,job_id,resource,action,context_sha,
                              decision,reason,policy_version,rule_id,approval_id,
                              created_at,layer,platform_policy_version,policy_scope
                         FROM policy_decisions WHERE tenant_id=:t
                        ORDER BY created_at DESC LIMIT :n""",
                    t=tenant_id, n=min(int(limit), 200))
        return [{"id": r[0], "owner_id": r[1], "job_id": r[2],
                 "resource": (json.loads(r[3]) if isinstance(r[3], str) else r[3]),
                 "action": r[4], "context_sha": r[5], "decision": r[6],
                 "reason": r[7], "policy_version": r[8], "rule_id": r[9],
                 "approval_id": r[10], "created_at": r[11],
                 "layer": r[12], "platform_policy_version": r[13],
                 "policy_scope": r[14]} for r in rows]
