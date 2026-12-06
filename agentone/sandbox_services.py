"""User-owned sandbox services (v60.5b foundation).

A sandbox service is a user-created service, peer to an Agent Service.  It is
created from a platform template (aio/code/browser) or a custom image and owns
immutable versions.  Agent binding and runtime execution are the next
increment; custom/aio versions are explicitly marked non-executable here.
"""
import hashlib
import json
import uuid

from . import config, sandbox_templates
from .lifecycle import LifecycleError, lock_owner

SCHEMA = """
CREATE TABLE IF NOT EXISTS sandbox_services (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  name TEXT NOT NULL,
  template TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS sandbox_service_versions (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  service_id TEXT NOT NULL REFERENCES sandbox_services(id) ON DELETE CASCADE,
  seq INT NOT NULL,
  runtime_kind TEXT NOT NULL DEFAULT 'container',
  template_version_id TEXT REFERENCES sandbox_template_versions(id),
  image TEXT,
  image_digest TEXT,
  tools JSONB NOT NULL DEFAULT '[]'::jsonb,
  resource_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
  network_policy JSONB NOT NULL DEFAULT '{}'::jsonb,
  execution_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  checksum TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(service_id,seq)
);
CREATE INDEX IF NOT EXISTS sandbox_service_versions_service
  ON sandbox_service_versions(service_id, seq DESC);
ALTER TABLE sandbox_service_versions ADD COLUMN IF NOT EXISTS tool_version_id TEXT;
ALTER TABLE sandbox_service_versions ADD COLUMN IF NOT EXISTS tool_version_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE tool_versions ADD COLUMN IF NOT EXISTS sandbox_service_version_id TEXT REFERENCES sandbox_service_versions(id);
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS sandbox_service_version_id TEXT REFERENCES sandbox_service_versions(id);
"""

TEMPLATE_TOOLS = {
    'aio': ['code_run', 'browser_open'],
    'code': ['code_run'],
    'browser': ['browser_open'],
}
TEMPLATES = ('aio', 'code', 'browser', 'custom')


def _row(r):
    return {'id': r[0], 'owner_id': r[1], 'name': r[2], 'template': r[3],
            'state': r[4], 'created_at': r[5], 'updated_at': r[6],
            'version_count': int(r[7]) if len(r) > 7 else 0,
            'latest_seq': int(r[8]) if len(r) > 8 and r[8] is not None else 0}


def _version(r):
    return {'id': r[0], 'service_id': r[1], 'seq': int(r[2]),
            'runtime_kind': r[3], 'template_version_id': r[4],
            'image': r[5], 'image_digest': r[6], 'tools': r[7] or [],
            'resource_profile': r[8] or {}, 'network_policy': r[9] or {},
            'execution_enabled': bool(r[10]), 'checksum': r[11],
            'state': r[12], 'created_at': r[13],
            'tool_version_id': r[14] if len(r) > 14 else None,
            'tool_version_ids': r[15] if len(r) > 15 else []}


def _bind_tools(con, owner, service_id, service_name, version_id, seq,
                template, payload, checksum):
    """Create Agent-bindable Tool Versions for an executable service version."""
    if not payload.get('execution_enabled'):
        return []
    kinds = {'code': ['code'], 'browser': ['browser'],
             'aio': ['code', 'browser']}.get(template, [])
    if template == 'custom' and 'code_run' in (payload.get('tools') or []):
        kinds = ['code']
    ids = []
    for kind in kinds:
        tool_id = 'sandbox-' + service_id + '-' + kind
        tv_id = 'tv-' + version_id + '-' + kind
        image = payload['image']
        if template == 'aio':
            image = (config.CODE_TOOL_IMAGE if kind == 'code'
                     else config.BROWSER_RUNTIME_IMAGE)
        con.run("""INSERT INTO tools(id,owner_id,source,source_ref,scope,name,
                                        description,state)
                   VALUES(:i,:o,'sandbox_service',:s,'tenant',:n,'','ACTIVE')
                   ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,
                                                 state='ACTIVE',
                                                 updated_at=now()""",
                i=tool_id, o=owner, s=service_id,
                n=service_name + ' · ' + kind)
        con.run("""INSERT INTO tool_versions(
                       id,tool_id,seq,execution_mode,tool_kind,image,
                       resource_profile,network_policy,timeout_seconds,
                       idle_ttl_seconds,sandbox_template_version_id,
                       sandbox_service_version_id,checksum,state)
                   VALUES(:i,:t,:seq,'managed',:k,:img,(:rp)::jsonb,
                          (:np)::jsonb,60,0,:tv,:sv,:c,'ACTIVE')
                   ON CONFLICT(id) DO NOTHING""",
                i=tv_id, t=tool_id, seq=seq, k=kind, img=image,
                rp=json.dumps(payload['resource_profile']),
                np=json.dumps(payload['network_policy']),
                tv=payload['template_version_id'], sv=version_id, c=checksum)
        ids.append(tv_id)
    con.run("""UPDATE sandbox_service_versions
                  SET tool_version_id=:first,tool_version_ids=(:ids)::jsonb
                WHERE id=:v""",
            first=ids[0] if ids else None, ids=json.dumps(ids), v=version_id)
    return ids


class SandboxServiceStore:
    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def _template_version(con, template):
        if template not in ('aio', 'code', 'browser'):
            return None
        try:
            return sandbox_templates.version(
                con, 'builtin-' + template + '-sandbox-v1',
                for_new=True, kind=template)
        except LifecycleError:
            return None

    def _version_payload(self, con, template, image, image_digest, tools):
        template_version = self._template_version(con, template)
        if template == 'custom':
            image = str(image or '').strip()
            if not image:
                raise LifecycleError('自定义镜像必须提供 image')
            tools = [str(t) for t in (tools or []) if str(t).strip()]
            if not tools:
                tools = ['code_run']
            resources = {}
            network = {}
            # The first custom-image contract is Code Tool compatible:
            # /health, /execute, /files on port 8099. Other tools stay
            # definition-only until a generic protocol is published.
            execution_enabled = 'code_run' in tools
        else:
            if template_version is None:
                raise LifecycleError('平台沙箱模板不可用')
            image = template_version['image']
            image_digest = image_digest or None
            tools = list(TEMPLATE_TOOLS.get(template) or [])
            resources = template_version['resource_profile'] or {}
            network = template_version['network_policy'] or {}
            # aio has no resident runtime contract yet; keep it defined only.
            execution_enabled = template in ('code', 'browser', 'aio')
        return {
            'runtime_kind': 'container',
            'template_version_id': template_version['id'] if template_version else None,
            'image': image, 'image_digest': image_digest,
            'tools': tools, 'resource_profile': resources,
            'network_policy': network, 'execution_enabled': execution_enabled,
        }

    def create(self, owner, name, template, image=None, image_digest=None,
               tools=None):
        name = str(name or '').strip()
        template = str(template or '').strip()
        if not name or len(name.encode()) > 120:
            raise LifecycleError('沙箱服务名称必填（≤120 字节）')
        if template not in TEMPLATES:
            raise LifecycleError('template=aio|code|browser|custom')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            if con.run("SELECT 1 FROM sandbox_services WHERE owner_id=:o AND name=:n AND state!='DELETED'",
                       o=owner, n=name):
                raise LifecycleError('同名沙箱服务已存在')
            payload = self._version_payload(
                con, template, image, image_digest, tools)
            sid, vid = str(uuid.uuid4()), str(uuid.uuid4())
            con.run("""INSERT INTO sandbox_services(id,owner_id,name,template)
                       VALUES(:i,:o,:n,:t)""",
                    i=sid, o=owner, n=name, t=template)
            checksum = hashlib.sha256(json.dumps(
                {**payload, 'template': template}, sort_keys=True,
                separators=(',', ':')).encode()).hexdigest()
            con.run("""INSERT INTO sandbox_service_versions(
                           id,service_id,seq,runtime_kind,template_version_id,
                           image,image_digest,tools,resource_profile,
                           network_policy,execution_enabled,checksum,state)
                       VALUES(:i,:s,1,:rk,:tv,:img,:dg,(:tools)::jsonb,
                              (:rp)::jsonb,(:np)::jsonb,:ee,:c,'DRAFT')""",
                    i=vid, s=sid, rk=payload['runtime_kind'],
                    tv=payload['template_version_id'], img=payload['image'],
                    dg=payload['image_digest'],
                    tools=json.dumps(payload['tools']),
                    rp=json.dumps(payload['resource_profile']),
                    np=json.dumps(payload['network_policy']),
                    ee=payload['execution_enabled'], c=checksum)
        return self.get(owner, sid)

    def list(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.id,s.owner_id,s.name,s.template,s.state,
                          s.created_at,s.updated_at,
                          (SELECT count(*) FROM sandbox_service_versions v
                            WHERE v.service_id=s.id),
                          (SELECT max(v.seq) FROM sandbox_service_versions v
                            WHERE v.service_id=s.id)
                     FROM sandbox_services s
                    WHERE s.owner_id=:o AND s.state!='DELETED'
                    ORDER BY s.created_at DESC""", o=owner)
        return [_row(r) for r in rows]

    def get(self, owner, service_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.id,s.owner_id,s.name,s.template,s.state,
                          s.created_at,s.updated_at FROM sandbox_services s
                    WHERE s.id=:i AND s.owner_id=:o""", i=service_id, o=owner)
            if not rows:
                raise LifecycleError('沙箱服务不存在')
            versions = con.run(
                """SELECT id,service_id,seq,runtime_kind,template_version_id,
                          image,image_digest,tools,resource_profile,
                          network_policy,execution_enabled,checksum,state,
                          created_at,tool_version_id,tool_version_ids
                     FROM sandbox_service_versions WHERE service_id=:s
                    ORDER BY seq DESC""", s=service_id)
        data = _row(rows[0])
        data['versions'] = [_version(r) for r in versions]
        return data

    def create_version(self, owner, service_id, image=None,
                       image_digest=None, tools=None):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT template,name FROM sandbox_services
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE'
                    FOR UPDATE""", i=service_id, o=owner)
            if not rows:
                raise LifecycleError('沙箱服务不存在或未启用')
            template, service_name = rows[0][0], rows[0][1]
            seq = con.run(
                """SELECT COALESCE(MAX(seq),0)+1 FROM sandbox_service_versions
                    WHERE service_id=:s""", s=service_id)[0][0]
            payload = self._version_payload(
                con, template, image, image_digest, tools)
            vid = str(uuid.uuid4())
            checksum = hashlib.sha256(json.dumps(
                {**payload, 'template': template, 'seq': seq},
                sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            con.run("""INSERT INTO sandbox_service_versions(
                           id,service_id,seq,runtime_kind,template_version_id,
                           image,image_digest,tools,resource_profile,
                           network_policy,execution_enabled,checksum,state)
                       VALUES(:i,:s,:seq,:rk,:tv,:img,:dg,(:tools)::jsonb,
                              (:rp)::jsonb,(:np)::jsonb,:ee,:c,'DRAFT')""",
                    i=vid, s=service_id, seq=seq, rk=payload['runtime_kind'],
                    tv=payload['template_version_id'], img=payload['image'],
                    dg=payload['image_digest'],
                    tools=json.dumps(payload['tools']),
                    rp=json.dumps(payload['resource_profile']),
                    np=json.dumps(payload['network_policy']),
                    ee=payload['execution_enabled'], c=checksum)
        return self.get(owner, service_id)

    def backfill(self, con=None):
        """Create bindable Tool Versions for executable versions from older builds.

        The caller may pass the schema-init connection so the backfill stays in
        the same transaction and never opens a second connection that could
        block on uncommitted DDL.
        """
        if con is not None:
            con.run("""UPDATE sandbox_service_versions
                          SET tool_version_ids=jsonb_build_array(tool_version_id)
                        WHERE tool_version_id IS NOT NULL
                          AND (tool_version_ids IS NULL
                               OR tool_version_ids='[]'::jsonb)""")
            rows = con.run(
                """SELECT v.id,v.service_id,v.seq,s.name,s.template,s.owner_id,v.image,
                          v.image_digest,v.tools,v.resource_profile,
                          v.network_policy,v.template_version_id,v.checksum
                     FROM sandbox_service_versions v
                     JOIN sandbox_services s ON s.id=v.service_id
                    WHERE v.execution_enabled=TRUE AND v.state='ACTIVE' AND v.tool_version_id IS NULL""")
            for r in rows:
                payload = {
                    'execution_enabled': True, 'image': r[6],
                    'template_version_id': r[11],
                    'resource_profile': r[9] or {},
                    'network_policy': r[10] or {},
                    'tools': r[8] or [],
                }
                _bind_tools(con, r[5], r[1], r[3], r[0], r[2], r[4],
                            payload, r[12])
            return
        with self.ledger._tx() as con:
            self.backfill(con)

    def bindable(self, owner):
        result = []
        for service in self.list(owner):
            detail = self.get(owner, service['id'])
            versions = [v for v in detail['versions']
                        if v['state'] == 'ACTIVE' and v['execution_enabled']
                        and v['tool_version_id']]
            if versions:
                result.append({'id': service['id'], 'name': service['name'],
                               'template': service['template'],
                               'versions': versions})
        return result

    @staticmethod
    def version_by_id(con, version_id):
        rows = con.run(
            """SELECT id,service_id,seq,runtime_kind,template_version_id,
                      image,image_digest,tools,resource_profile,network_policy,
                      execution_enabled,checksum,state,created_at,tool_version_id,tool_version_ids
                 FROM sandbox_service_versions WHERE id=:i""", i=version_id)
        if not rows:
            raise LifecycleError('沙箱服务版本不存在')
        return _version(rows[0])

    def publish(self, owner, service_id, version_id):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT v.id,v.seq,v.runtime_kind,v.template_version_id,
                          v.image,v.image_digest,v.tools,v.resource_profile,
                          v.network_policy,v.execution_enabled,v.checksum,
                          v.state,s.name,s.template,s.state
                     FROM sandbox_service_versions v
                     JOIN sandbox_services s ON s.id=v.service_id
                    WHERE v.id=:v AND v.service_id=:sid AND s.owner_id=:o
                    FOR UPDATE OF v,s""",
                v=version_id, sid=service_id, o=owner)
            if not rows:
                raise LifecycleError('沙箱服务版本不存在')
            r = rows[0]
            if r[14] != 'ACTIVE':
                raise LifecycleError('沙箱服务未启用')
            if r[11] == 'ACTIVE':
                return self.get(owner, service_id)
            if r[11] != 'DRAFT':
                raise LifecycleError('只有草稿版本可以发布')
            payload = {'execution_enabled': bool(r[9]), 'image': r[4],
                       'template_version_id': r[3],
                       'resource_profile': r[7] or {},
                       'network_policy': r[8] or {},
                       'tools': r[6] or []}
            con.run("""UPDATE sandbox_service_versions SET state='ACTIVE'
                        WHERE id=:v""", v=version_id)
            _bind_tools(con, owner, service_id, r[12], version_id, r[1],
                        r[13], payload, r[10])
        return self.get(owner, service_id)

    def transition(self, owner, service_id, action, expected_state=None):
        action = str(action or '')
        if action not in ('offline', 'restore', 'delete'):
            raise LifecycleError('action=offline|restore|delete')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run("""SELECT state FROM sandbox_services
                               WHERE id=:i AND owner_id=:o FOR UPDATE""",
                           i=service_id, o=owner)
            if not rows:
                raise LifecycleError('沙箱服务不存在')
            current = rows[0][0]
            if expected_state and expected_state != current:
                raise LifecycleError('沙箱服务状态已变化，请刷新')
            if action == 'delete' and current not in ('OFFLINE', 'DISABLED'):
                raise LifecycleError('请先下线沙箱服务')
            target = ('OFFLINE' if action == 'offline' else
                      'ACTIVE' if action == 'restore' else 'DELETED')
            con.run("""UPDATE sandbox_services SET state=:s,updated_at=now()
                        WHERE id=:i AND owner_id=:o""",
                    s=target, i=service_id, o=owner)
        return self.get(owner, service_id)
