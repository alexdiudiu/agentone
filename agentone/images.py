"""Owner-scoped image catalog and governance.

The registry stores blobs; this module owns the platform view: repositories,
immutable digests, runtime compatibility, quotas, scan/SBOM evidence, approval
and short-lived push/pull credentials.  Deployment must reference an approved
digest, never a floating tag.  Capturing a running instance is an explicit,
audited request and is disabled per repository by default.
"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid

from . import config
from .lifecycle import LifecycleError as ImageError, lock_owner

NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
RUNTIME_KINDS = ("container", "vm", "cube")
SOURCES = ("upload", "capture", "external")
ACTIONS = ("pull", "push")
GIB = 1024 ** 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS image_repositories (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  name TEXT NOT NULL,
  namespace TEXT NOT NULL,
  runtime_kinds TEXT[] NOT NULL DEFAULT '{container}',
  quota_bytes BIGINT NOT NULL DEFAULT 10737418240,
  capture_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(owner_id, name),
  UNIQUE(namespace)
);
ALTER TABLE image_repositories
  DROP CONSTRAINT IF EXISTS image_repositories_owner_id_fkey;
CREATE TABLE IF NOT EXISTS image_versions (
  id TEXT PRIMARY KEY,
  repository_id TEXT NOT NULL REFERENCES image_repositories(id),
  owner_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  runtime_kind TEXT NOT NULL,
  size_bytes BIGINT NOT NULL,
  media_type TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'upload',
  source_ref TEXT,
  scan_state TEXT NOT NULL DEFAULT 'PENDING',
  scan_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
  sbom JSONB,
  approval_state TEXT NOT NULL DEFAULT 'PENDING',
  decided_by TEXT,
  decided_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(repository_id, digest)
);
CREATE INDEX IF NOT EXISTS image_versions_repo
  ON image_versions(repository_id, created_at DESC);
CREATE TABLE IF NOT EXISTS image_credentials (
  id TEXT PRIMARY KEY,
  repository_id TEXT NOT NULL,
  owner_id TEXT NOT NULL,
  actions TEXT[] NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS registry_accounts (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  repository_id TEXT NOT NULL,
  username TEXT NOT NULL UNIQUE,
  htpasswd TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  actions TEXT[] NOT NULL DEFAULT '{pull,push}',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  revoked_at TIMESTAMPTZ
);
ALTER TABLE registry_accounts
  ADD COLUMN IF NOT EXISTS actions TEXT[] NOT NULL DEFAULT '{pull,push}';
ALTER TABLE registry_accounts
  ALTER COLUMN repository_id DROP NOT NULL;
ALTER TABLE registry_accounts
  ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'repository';
CREATE INDEX IF NOT EXISTS registry_accounts_owner
  ON registry_accounts(owner_id, state);
CREATE TABLE IF NOT EXISTS image_captures (
  id TEXT PRIMARY KEY,
  repository_id TEXT NOT NULL,
  owner_id TEXT NOT NULL,
  source_kind TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'REQUESTED',
  requested_by TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_credential(claims, key):
    if not key:
        raise ValueError("signing key required")
    body = _b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    mac = hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()
    return body + "." + mac


def verify_credential_token(token, key, now=None):
    """Return claims or None; signature and expiry only, no database."""
    if not key or not isinstance(token, str) or "." not in token:
        return None
    body, mac = token.rsplit(".", 1)
    expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, expected):
        return None
    try:
        claims = json.loads(_unb64(body))
    except Exception:
        return None
    now = time.time() if now is None else now
    if float(claims.get("exp") or 0) <= now:
        return None
    return claims


def htpasswd_digest(password):
    """Bcrypt line accepted by distribution's go-htpasswd.

    The registry rejected {SHA} in this deployment; bcrypt ($2b$) is the
    supported format. Python's crypt supplies Blowfish on the Linux image.
    """
    try:
        import crypt
    except ImportError as exc:
        raise ImageError("bcrypt backend unavailable") from exc
    if not hasattr(crypt, "METHOD_BLOWFISH"):
        raise ImageError("blowfish crypt backend unavailable")
    line = crypt.crypt(str(password), crypt.mksalt(crypt.METHOD_BLOWFISH))
    # Some libc implementations silently fall back to DES (13 chars). Treat
    # that as an unavailable backend instead of storing a weak hash.
    if not isinstance(line, str) or not line.startswith("$2") or len(line) != 60:
        raise ImageError("bcrypt backend returned an invalid hash")
    return line


def _row_repository(r):
    return {"id": r[0], "owner_id": r[1], "name": r[2], "namespace": r[3],
            "runtime_kinds": list(r[4] or []), "quota_bytes": int(r[5]),
            "capture_enabled": bool(r[6]), "state": r[7],
            "created_at": r[8]}


def _row_repository_summary(r):
    repo = _row_repository(r[:9])
    repo.update({"used_bytes": int(r[9] or 0),
                 "version_count": int(r[10] or 0),
                 "approved_count": int(r[11] or 0),
                 "pending_count": int(r[12] or 0),
                 "last_version_at": r[13]})
    return repo


def _row_version(r):
    return {"id": r[0], "repository_id": r[1], "owner_id": r[2],
            "digest": r[3], "runtime_kind": r[4], "size_bytes": int(r[5]),
            "media_type": r[6], "source": r[7], "source_ref": r[8],
            "scan_state": r[9], "scan_summary": r[10], "sbom": r[11],
            "approval_state": r[12], "decided_by": r[13],
            "decided_at": r[14], "created_at": r[15]}


REPO_COLUMNS = """id,owner_id,name,namespace,runtime_kinds,quota_bytes,
                  capture_enabled,state,created_at"""
VERSION_COLUMNS = """id,repository_id,owner_id,digest,runtime_kind,size_bytes,
                     media_type,source,source_ref,scan_state,scan_summary,sbom,
                     approval_state,decided_by,decided_at,created_at"""
VERSION_COLUMNS_ALIAS = """v.id,v.repository_id,v.owner_id,v.digest,
       v.runtime_kind,v.size_bytes,v.media_type,v.source,v.source_ref,
       v.scan_state,v.scan_summary,v.sbom,v.approval_state,v.decided_by,
       v.decided_at,v.created_at"""
REPO_SUMMARY_SQL = """SELECT r.id,r.owner_id,r.name,r.namespace,r.runtime_kinds,
       r.quota_bytes,r.capture_enabled,r.state,r.created_at,
       COALESCE(SUM(v.size_bytes) FILTER (WHERE v.approval_state<>'REJECTED'),0),
       COUNT(v.id),
       COUNT(v.id) FILTER (WHERE v.approval_state='APPROVED'),
       COUNT(v.id) FILTER (WHERE v.approval_state='PENDING'),
       MAX(v.created_at)
  FROM image_repositories r
  LEFT JOIN image_versions v ON v.repository_id=r.id
 WHERE r.owner_id=:o AND r.tenant_id=:t"""


class ImageStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-image-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)
            from . import tenancy
            tenancy.ensure_columns(con, tenancy.IMAGE_TABLES)
            tenancy.enable_rls(con)
            tenancy.ensure_app_role(con)

    # ------------------------------------------------------------- repositories
    def create_repository(self, owner, name, runtime_kinds=("container",),
                          quota_bytes=10 * GIB, capture_enabled=False):
        name = str(name or "").strip().lower()
        if not NAME.match(name):
            raise ImageError("repository name must be 2-63 chars of a-z0-9._-")
        kinds = [k for k in RUNTIME_KINDS if k in (runtime_kinds or ())]
        if not kinds:
            raise ImageError("at least one runtime kind is required")
        quota = int(quota_bytes or 0)
        if not GIB // 2 <= quota <= 1024 * GIB:
            raise ImageError("quota must be between 512 MiB and 1 TiB")
        namespace = "agentone/%s/%s" % (str(owner)[:8], name)
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            existing = con.run(
                "SELECT id FROM image_repositories WHERE owner_id=:o AND name=:n",
                o=owner, n=name)
            if existing:
                raise ImageError("repository already exists")
            repo_id = str(uuid.uuid4())
            con.run(
                """INSERT INTO image_repositories(
                       id,owner_id,tenant_id,name,namespace,runtime_kinds,
                       quota_bytes,capture_enabled)
                   VALUES(:i,:o,:t,:n,:ns,:k,:q,:c)""",
                i=repo_id, o=owner, t=config.TENANT_ID, n=name, ns=namespace,
                k=kinds, q=quota, c=bool(capture_enabled))
            rows = con.run("SELECT " + REPO_COLUMNS +
                           " FROM image_repositories WHERE id=:i", i=repo_id)
        return _row_repository(rows[0])

    def list_repositories(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                REPO_SUMMARY_SQL + " GROUP BY r.id ORDER BY r.created_at DESC",
                o=owner, t=config.TENANT_ID)
        return [_row_repository_summary(r) for r in rows]

    def repository_detail(self, owner, repo_id):
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id, active=False)
            rows = con.run(REPO_SUMMARY_SQL + " AND r.id=:i GROUP BY r.id",
                           o=owner, t=config.TENANT_ID, i=repo_id)
            accounts = con.run(
                """SELECT count(*) FROM registry_accounts
                    WHERE repository_id=:r AND tenant_id=:t AND state='ACTIVE'""",
                r=repo_id, t=config.TENANT_ID)[0][0]
            used, _ = self._repository_usage(
                con, owner, repo_id, active_only=False)
        if not rows:
            raise ImageError("repository not found")
        detail = _row_repository_summary(rows[0])
        detail["active_accounts"] = int(accounts)
        detail["in_use"] = used
        return detail

    def _repository(self, con, owner, repo_id, active=True):
        rows = con.run(
            "SELECT " + REPO_COLUMNS +
            " FROM image_repositories WHERE id=:i AND owner_id=:o FOR UPDATE",
            i=repo_id, o=owner)
        if not rows:
            raise ImageError("repository not found")
        repo = _row_repository(rows[0])
        if active and repo["state"] != "ACTIVE":
            raise ImageError("repository is not active")
        return repo

    def set_capture(self, owner, repo_id, enabled):
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id)
            con.run("UPDATE image_repositories SET capture_enabled=:c WHERE id=:i",
                    c=bool(enabled), i=repo_id)
        return self._repo_by_id(owner, repo_id)

    def _repo_by_id(self, owner, repo_id):
        with self.ledger._tx() as con:
            return self._repository(con, owner, repo_id, active=False)

    # ----------------------------------------------------------------- versions
    def register_version(self, owner, repo_id, digest, runtime_kind,
                         size_bytes, media_type="", source="upload",
                         source_ref=None):
        digest = str(digest or "").strip().lower()
        if not DIGEST.match(digest):
            raise ImageError("digest must be sha256:<64 hex>")
        runtime_kind = str(runtime_kind or "")
        if runtime_kind not in RUNTIME_KINDS:
            raise ImageError("runtime_kind must be container, vm or cube")
        source = str(source or "upload")
        if source not in SOURCES:
            raise ImageError("source must be upload, capture or external")
        size = int(size_bytes or 0)
        if size <= 0:
            raise ImageError("size_bytes must be positive")
        with self.ledger._tx() as con:
            repo = self._repository(con, owner, repo_id)
            if runtime_kind not in repo["runtime_kinds"]:
                raise ImageError("runtime kind not enabled for this repository")
            if source == "capture":
                if not repo["capture_enabled"]:
                    raise ImageError("capture is disabled for this repository")
                if not source_ref:
                    raise ImageError("capture requires a source reference")
            used = con.run(
                "SELECT COALESCE(SUM(size_bytes),0) FROM image_versions "
                "WHERE repository_id=:r AND approval_state<>'REJECTED'",
                r=repo_id)[0][0]
            if int(used) + size > repo["quota_bytes"]:
                raise ImageError("repository quota exceeded")
            version_id = str(uuid.uuid4())
            con.run(
                """INSERT INTO image_versions(
                       id,repository_id,owner_id,tenant_id,digest,runtime_kind,
                       size_bytes,media_type,source,source_ref)
                   VALUES(:i,:r,:o,:t,:d,:k,:s,:m,:src,:ref)
                   ON CONFLICT (repository_id,digest) DO NOTHING""",
                i=version_id, r=repo_id, o=owner, t=config.TENANT_ID,
                d=digest, k=runtime_kind, s=size,
                m=str(media_type or "")[:200], src=source,
                ref=str(source_ref or "")[:500] or None)
            rows = con.run("SELECT " + VERSION_COLUMNS +
                           " FROM image_versions WHERE repository_id=:r AND digest=:d",
                           r=repo_id, d=digest)
        return _row_version(rows[0])

    def list_versions(self, owner, repo_id):
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id, active=False)
            rows = con.run(
                "SELECT " + VERSION_COLUMNS + " FROM image_versions "
                "WHERE repository_id=:r AND tenant_id=:t "
                "ORDER BY created_at DESC", r=repo_id, t=config.TENANT_ID)
            versions = [_row_version(r) for r in rows]
            usage = self._usage_rows(con, owner, [v["digest"] for v in versions])
        for version in versions:
            version["used_by"] = usage.get(version["digest"], [])
            version["in_use"] = bool(version["used_by"])
        return versions

    def usage_for_digest(self, owner, digest):
        with self.ledger._tx() as con:
            return self._usage_rows(con, owner, [digest]).get(digest, [])

    def version_detail(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run("SELECT " + VERSION_COLUMNS +
                           " FROM image_versions WHERE id=:i AND owner_id=:o",
                           i=version_id, o=owner)
            if not rows:
                raise ImageError("image version not found")
            version = _row_version(rows[0])
            repo = con.run(
                "SELECT " + REPO_COLUMNS +
                " FROM image_repositories WHERE id=:i AND owner_id=:o",
                i=version["repository_id"], o=owner)
            usage = self._usage_rows(con, owner, [version["digest"]])
        version["repository"] = _row_repository(repo[0]) if repo else None
        version["used_by"] = usage.get(version["digest"], [])
        version["in_use"] = bool(version["used_by"])
        return version

    def _usage_rows(self, con, owner, digests):
        """Which drafts, versions and services reference these digests."""
        digests = [d for d in dict.fromkeys(digests or []) if d]
        if not digests:
            return {}
        raw = json.dumps(digests)
        rows = con.run(
            """SELECT d.image_digest,'draft',d.agent_id,a.name,d.updated_at
                 FROM agent_drafts d JOIN platform_agents a ON a.id=d.agent_id
                WHERE d.owner_id=:o AND d.tenant_id=:t
                  AND d.image_digest IN (SELECT jsonb_array_elements_text((:d)::jsonb))
               UNION ALL
               SELECT v.image_digest,'version',v.id,a.name,v.created_at
                 FROM agent_versions v JOIN platform_agents a ON a.id=v.agent_id
                WHERE v.owner_id=:o AND v.tenant_id=:t
                  AND v.image_digest IN (SELECT jsonb_array_elements_text((:d)::jsonb))
               UNION ALL
               SELECT v.image_digest,'deployment',p.id,p.name,p.updated_at
                 FROM agent_deployments p
                 JOIN agent_versions v ON v.id=p.active_version_id
                WHERE p.owner_id=:o AND p.tenant_id=:t AND p.state<>'DELETED'
                  AND v.image_digest IN (SELECT jsonb_array_elements_text((:d)::jsonb))""",
            o=owner, t=config.TENANT_ID, d=raw)
        usage = {}
        for digest, kind, record_id, name, at in rows:
            usage.setdefault(digest, []).append(
                {"kind": kind, "id": record_id, "name": name, "at": at})
        return usage

    def _repository_usage(self, con, owner, repo_id, active_only=True):
        sql = ("SELECT digest FROM image_versions "
               "WHERE repository_id=:r AND tenant_id=:t")
        if active_only:
            sql += " AND approval_state<>'REJECTED'"
        rows = con.run(sql, r=repo_id, t=config.TENANT_ID)
        usage = self._usage_rows(con, owner, [row[0] for row in rows])
        return bool(usage), usage

    def set_repository_state(self, owner, repo_id, action):
        if action not in ("offline", "restore", "delete"):
            raise ImageError("action must be offline, restore or delete")
        target = {"offline": "OFFLINE", "restore": "ACTIVE",
                  "delete": "DELETED"}[action]
        with self.ledger._tx() as con:
            repo = self._repository(con, owner, repo_id, active=False)
            if action == "delete":
                if repo["state"] != "OFFLINE":
                    raise ImageError("repository must be offline before delete")
                used, _ = self._repository_usage(con, owner, repo_id)
                if used:
                    raise ImageError("repository is still referenced by an agent")
            con.run(
                "UPDATE image_repositories SET state=:s "
                "WHERE id=:i AND owner_id=:o AND tenant_id=:t",
                s=target, i=repo_id, o=owner, t=config.TENANT_ID)
        return self._repo_by_id(owner, repo_id)

    def _version(self, con, owner, version_id):
        rows = con.run("SELECT " + VERSION_COLUMNS +
                       " FROM image_versions WHERE id=:i AND owner_id=:o FOR UPDATE",
                       i=version_id, o=owner)
        if not rows:
            raise ImageError("image version not found")
        return _row_version(rows[0])

    def record_scan(self, owner, version_id, passed, summary=None, sbom=None):
        with self.ledger._tx() as con:
            version = self._version(con, owner, version_id)
            if version["scan_state"] == "PASSED":
                raise ImageError("scan result is already recorded")
            state = "PASSED" if passed else "FAILED"
            con.run(
                """UPDATE image_versions SET scan_state=:s,
                       scan_summary=(:m)::jsonb, sbom=(:b)::jsonb
                    WHERE id=:i""",
                s=state, m=json.dumps(summary or {}), b=json.dumps(sbom) if sbom else None,
                i=version_id)
        version["scan_state"] = state
        version["scan_summary"] = summary or {}
        version["sbom"] = sbom
        return version

    def decide_version(self, owner, version_id, action, actor):
        if action not in ("approve", "reject"):
            raise ImageError("action must be approve or reject")
        state = "APPROVED" if action == "approve" else "REJECTED"
        with self.ledger._tx() as con:
            version = self._version(con, owner, version_id)
            if version["approval_state"] != "PENDING":
                raise ImageError("image version already decided")
            if action == "approve" and version["scan_state"] != "PASSED":
                raise ImageError("scan must pass before approval")
            con.run("""UPDATE image_versions SET approval_state=:s,
                           decided_by=:a, decided_at=now() WHERE id=:i""",
                    s=state, a=actor, i=version_id)
        return {"id": version_id, "approval_state": state}

    def deployable_digest(self, owner, digest):
        """Catalog gate for BYO image: an approved digest owned by the caller."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT """ + VERSION_COLUMNS_ALIAS + """,r.name,r.namespace
                     FROM image_versions v
                     JOIN image_repositories r ON r.id=v.repository_id
                    WHERE v.owner_id=:o AND v.tenant_id=:t AND v.digest=:d
                      AND r.state='ACTIVE' AND v.scan_state='PASSED'
                      AND v.approval_state='APPROVED'
                      AND v.runtime_kind = ANY(r.runtime_kinds)""",
                o=owner, t=config.TENANT_ID, d=str(digest or "").strip().lower())
        if not rows:
            raise ImageError("image is not an approved catalog digest")
        version = _row_version(rows[0])
        version["repository_name"] = rows[0][16]
        version["namespace"] = rows[0][17]
        return version

    def list_deployable(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT """ + VERSION_COLUMNS_ALIAS + """,
                          r.name,r.namespace
                     FROM image_versions v
                     JOIN image_repositories r ON r.id=v.repository_id
                    WHERE v.owner_id=:o AND v.tenant_id=:t
                      AND r.state='ACTIVE' AND v.scan_state='PASSED'
                      AND v.approval_state='APPROVED'
                      AND v.runtime_kind = ANY(r.runtime_kinds)
                    ORDER BY v.created_at DESC""",
                o=owner, t=config.TENANT_ID)
        items = []
        for row in rows:
            version = _row_version(row)
            version["repository_name"] = row[16]
            version["namespace"] = row[17]
            items.append(version)
        return items

    def deployable(self, owner, version_id):
        """Deployment gate: active repo, passed scan, approved digest."""
        with self.ledger._tx() as con:
            version = con.run("SELECT " + VERSION_COLUMNS +
                              " FROM image_versions WHERE id=:i AND owner_id=:o",
                              i=version_id, o=owner)
            if not version:
                raise ImageError("image version not found")
            version = _row_version(version[0])
            repo = self._repository(con, owner, version["repository_id"])
        if version["scan_state"] != "PASSED":
            raise ImageError("image scan has not passed")
        if version["approval_state"] != "APPROVED":
            raise ImageError("image is not approved")
        if version["runtime_kind"] not in repo["runtime_kinds"]:
            raise ImageError("runtime kind no longer enabled")
        return version

    # ------------------------------------------------------- registry accounts
    def issue_registry_account(self, owner, repo_id, actions=("pull", "push")):
        """One active basic-auth account per owner/repository; password once."""
        actions = [a for a in ("pull", "push") if a in (actions or ())]
        if not actions:
            raise ImageError("at least one registry action is required")
        password = secrets.token_urlsafe(24)
        username = "u-%s-%s" % (str(owner)[:8], secrets.token_hex(4))
        line = htpasswd_digest(password)
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id)
            con.run("""UPDATE registry_accounts SET state='REVOKED',revoked_at=now()
                        WHERE owner_id=:o AND repository_id=:r AND state='ACTIVE'""",
                    o=owner, r=repo_id)
            account_id = str(uuid.uuid4())
            con.run("""INSERT INTO registry_accounts(
                           id,owner_id,tenant_id,repository_id,username,htpasswd,
                           actions)
                       VALUES(:i,:o,:t,:r,:u,:h,:a)""",
                    i=account_id, o=owner, t=config.TENANT_ID, r=repo_id,
                    u=username, h=line, a=actions)
        return {"id": account_id, "username": username, "password": password}

    def issue_tenant_puller(self, owner):
        """One active tenant-wide pull account used by cluster nodes."""
        password = secrets.token_urlsafe(24)
        username = "t-%s-%s" % (str(config.TENANT_ID)[:8], secrets.token_hex(4))
        line = htpasswd_digest(password)
        with self.ledger._tx() as con:
            con.run("""UPDATE registry_accounts SET state='REVOKED',revoked_at=now()
                        WHERE scope='tenant' AND tenant_id=:t AND state='ACTIVE'""",
                    t=config.TENANT_ID)
            account_id = str(uuid.uuid4())
            con.run("""INSERT INTO registry_accounts(
                           id,owner_id,tenant_id,repository_id,username,htpasswd,
                           actions,scope)
                       VALUES(:i,:o,:t,NULL,:u,:h,'{pull}','tenant')""",
                    i=account_id, o=owner, t=config.TENANT_ID,
                    u=username, h=line)
        return {"id": account_id, "username": username,
                "password": password, "scope": "tenant", "actions": ["pull"]}

    def revoke_registry_account(self, owner, account_id):
        with self.ledger._tx() as con:
            rows = con.run("""UPDATE registry_accounts SET state='REVOKED',
                                  revoked_at=now()
                               WHERE id=:i AND owner_id=:o AND state='ACTIVE'
                               RETURNING id""", i=account_id, o=owner)
            if not rows:
                raise ImageError("registry account not found or already revoked")
        return {"id": account_id, "state": "REVOKED"}

    def list_registry_accounts(self, owner, repo_id=None):
        with self.ledger._tx() as con:
            if repo_id:
                self._repository(con, owner, repo_id, active=False)
                rows = con.run("""SELECT id,repository_id,username,state,
                                           actions,created_at,revoked_at
                                    FROM registry_accounts
                                   WHERE owner_id=:o AND repository_id=:r
                                     AND scope='repository'
                                   ORDER BY created_at DESC""", o=owner, r=repo_id)
            else:
                rows = con.run("""SELECT id,repository_id,username,state,
                                           actions,created_at,revoked_at
                                    FROM registry_accounts WHERE owner_id=:o
                                     AND scope='repository'
                                   ORDER BY created_at DESC""", o=owner)
        return [{"id": r[0], "repository_id": r[1], "username": r[2],
                 "state": r[3], "actions": list(r[4] or []),
                 "created_at": r[5], "revoked_at": r[6]} for r in rows]

    def list_credentials(self, owner, repo_id):
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id, active=False)
            rows = con.run(
                """SELECT id,repository_id,actions,state,expires_at,created_at
                     FROM image_credentials
                    WHERE owner_id=:o AND repository_id=:r AND tenant_id=:t
                    ORDER BY created_at DESC""",
                o=owner, r=repo_id, t=config.TENANT_ID)
        return [{"id": r[0], "repository_id": r[1], "actions": list(r[2] or []),
                 "state": r[3], "expires_at": r[4], "created_at": r[5]}
                for r in rows]

    def verify_registry_account(self, username, password):
        """Basic-auth verification for the registry token endpoint."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT a.id,a.repository_id,a.htpasswd,a.actions,
                          a.scope,a.tenant_id,r.namespace
                     FROM registry_accounts a
                     LEFT JOIN image_repositories r ON r.id=a.repository_id
                    WHERE a.username=:u AND a.state='ACTIVE'""",
                u=str(username or ""))
        if not rows:
            raise ImageError("invalid registry credentials")
        (account_id, repository_id, stored, actions, scope, tenant_id,
         namespace) = rows[0]
        try:
            import crypt
            valid = crypt.crypt(str(password or ""), stored) == stored
        except Exception:
            valid = False
        if not valid:
            raise ImageError("invalid registry credentials")
        return {"id": account_id, "repository_id": repository_id,
                "actions": list(actions or []), "namespace": namespace,
                "scope": scope or "repository",
                "tenant_id": tenant_id or "default"}

    def repository_by_namespace(self, namespace):
        with self.ledger._tx() as con:
            rows = con.run(
                "SELECT " + REPO_COLUMNS + ",tenant_id"
                " FROM image_repositories WHERE namespace=:n",
                n=str(namespace or ""))
        if not rows:
            return None
        repo = _row_repository(rows[0][:9])
        repo["tenant_id"] = rows[0][9]
        return repo

    def render_htpasswd(self):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT username,htpasswd FROM registry_accounts
                               WHERE state='ACTIVE' ORDER BY username""")
        return "".join("%s:%s\n" % (r[0], r[1]) for r in rows)

    # --------------------------------------------------------------- capture
    def request_capture(self, owner, repo_id, source_kind, source_ref):
        if source_kind not in RUNTIME_KINDS:
            raise ImageError("source_kind must be container, vm or cube")
        if not str(source_ref or "").strip():
            raise ImageError("source reference required")
        with self.ledger._tx() as con:
            repo = self._repository(con, owner, repo_id)
            if not repo["capture_enabled"]:
                raise ImageError("capture is disabled for this repository")
            capture_id = str(uuid.uuid4())
            con.run("""INSERT INTO image_captures(
                           id,repository_id,owner_id,tenant_id,source_kind,
                           source_ref,requested_by)
                       VALUES(:i,:r,:o,:t,:k,:s,:u)""",
                    i=capture_id, r=repo_id, o=owner, t=config.TENANT_ID,
                    k=source_kind, s=str(source_ref)[:500], u=owner)
        return {"id": capture_id, "state": "REQUESTED"}

    def list_captures(self, owner, repo_id):
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id, active=False)
            rows = con.run(
                """SELECT id,source_kind,source_ref,state,created_at
                     FROM image_captures WHERE repository_id=:r
                    ORDER BY created_at DESC""", r=repo_id)
        return [{"id": r[0], "source_kind": r[1], "source_ref": r[2],
                 "state": r[3], "created_at": r[4]} for r in rows]

    # ------------------------------------------------------------- credentials
    def issue_credential(self, owner, repo_id, actions=("pull",), ttl=900):
        key = config.IMAGE_TOKEN_KEY
        if not key:
            raise ImageError("image token signing key is not configured")
        actions = [a for a in ACTIONS if a in (actions or ())]
        if not actions:
            raise ImageError("at least one pull/push action is required")
        ttl = max(60, min(int(ttl), 3600))
        expires = int(time.time()) + ttl
        with self.ledger._tx() as con:
            self._repository(con, owner, repo_id)
            cred_id = str(uuid.uuid4())
            con.run("""INSERT INTO image_credentials(
                           id,repository_id,owner_id,tenant_id,actions,
                           expires_at)
                       VALUES(:i,:r,:o,:t,:a,to_timestamp(:e))""",
                    i=cred_id, r=repo_id, o=owner, t=config.TENANT_ID,
                    a=actions, e=expires)
        claims = {"cid": cred_id, "repo": repo_id, "owner": owner,
                  "act": actions, "exp": expires,
                  "nonce": secrets.token_hex(8)}
        return {"id": cred_id, "token": sign_credential(claims, key),
                "actions": actions, "expires_at": expires}

    def verify_image_token(self, token):
        claims = verify_credential_token(token, config.IMAGE_TOKEN_KEY)
        if not claims:
            raise ImageError("invalid or expired image credential")
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT state,actions,repository_id,owner_id,
                          expires_at>now() AS fresh
                     FROM image_credentials WHERE id=:i""", i=claims["cid"])
            if not rows or rows[0][0] != "ACTIVE" or not rows[0][3]:
                raise ImageError("image credential is revoked or expired")
        return claims

    def authorize_action(self, token, repository_id, action):
        """Contract for the future registry proxy: token scope must match."""
        if action not in ACTIONS:
            raise ImageError("action must be pull or push")
        claims = self.verify_image_token(token)
        if claims.get("repo") != repository_id:
            raise ImageError("credential is scoped to another repository")
        if action not in (claims.get("act") or []):
            raise ImageError("credential does not grant %s" % action)
        return claims

    def revoke_credential(self, owner, credential_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE image_credentials SET state='REVOKED'
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE'
                    RETURNING id""", i=credential_id, o=owner)
            if not rows:
                raise ImageError("credential not found or already revoked")
        return {"id": credential_id, "state": "REVOKED"}
