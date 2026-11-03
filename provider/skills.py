"""Private instruction artifacts. Skill content never grants runtime authority."""
import hashlib
import json
import re
import time

from .agent_domain import AgentDomain, Quota
from .conversations import canonical, identifier
from .db import Conflict
from .harness_definitions import revision
from .products import Products, require

SCHEMA = '''
CREATE TABLE IF NOT EXISTS skills(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,description TEXT NOT NULL,
 instructions TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN ('ACTIVE','ARCHIVED')),
 created_at REAL NOT NULL,updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS skill_versions(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),skill_id TEXT NOT NULL REFERENCES skills(id),
 version INTEGER NOT NULL,skill_revision INTEGER NOT NULL,name TEXT NOT NULL,description TEXT NOT NULL,
 instructions TEXT NOT NULL,content_sha256 TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('ACTIVE','REVOKED')),
 created_at REAL NOT NULL,UNIQUE(skill_id,version),UNIQUE(skill_id,skill_revision));
CREATE INDEX IF NOT EXISTS skill_owner ON skills(owner,created_at,id);
'''


class Skills:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def validate(payload):
        if type(payload) is not dict or set(payload) != {'name', 'description', 'instructions'}:
            raise ValueError('Invalid skill fields')
        name, description, instructions = (payload[k] for k in ('name', 'description', 'instructions'))
        if type(name) is not str or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or len(name) > 64:
            raise ValueError('Invalid skill name')
        if type(description) is not str or not description.strip() or len(description) > 1024 or any(ord(c) < 32 for c in description):
            raise ValueError('Invalid skill description')
        if type(instructions) is not str or not instructions.strip() or '\0' in instructions:
            raise ValueError('Invalid skill instructions')
        if len(instructions.encode('utf-8')) > 8000:
            raise Quota('Skill instructions exceed 8000 UTF-8 bytes')
        canonical(payload, 12000)

    @staticmethod
    def content(row):
        return {k: row[k] for k in ('name', 'description', 'instructions')}

    @staticmethod
    def view(row, *, body=False):
        return {k: row[k] for k in row.keys() if k != 'owner' and (body or k != 'instructions')}

    @staticmethod
    def active(con, owner, ref):
        row = AgentDomain.owned(con, 'skills', ref, owner)
        if row['state'] != 'ACTIVE':
            raise Conflict('Skill is archived')
        return row

    @classmethod
    def checked_version(cls, con, owner, ref):
        row = AgentDomain.owned(con, 'skill_versions', ref, owner)
        content = cls.content(row)
        cls.validate(content)
        if hashlib.sha256(canonical(content, 12000).encode()).hexdigest() != row['content_sha256']:
            raise Conflict('Skill version content integrity failed')
        return row

    @classmethod
    def binding(cls, con, owner, ref):
        """Resolve a new explicit binding; callers still enforce their own permissions."""
        row = cls.checked_version(con, owner, ref)
        cls.active(con, owner, row['skill_id'])
        if row['state'] != 'ACTIVE':
            raise Conflict('Skill version is revoked')
        return cls.view(row, body=True)

    def create(self, owner, payload, key):
        self.validate(payload)
        def perform(con):
            AgentDomain.quota(con, 'skills', owner, 16)
            now = time.time(); ref = identifier('skill')
            con.execute("INSERT INTO skills VALUES(?,?,?,?,?,0,'ACTIVE',?,?)",
                        (ref, owner, payload['name'], payload['description'], payload['instructions'], now, now))
            return self.view(AgentDomain.owned(con, 'skills', ref, owner), body=True)
        return Products(self.store).mutation(owner, 'skill-create', key, payload, 'register', perform)

    def listing(self, owner):
        with self.store.tx() as con:
            require(con, owner, 'register')
            return [self.view(r) for r in con.execute('SELECT * FROM skills WHERE owner=? ORDER BY created_at DESC,id LIMIT 16', (owner,))]

    def get(self, owner, ref):
        with self.store.tx() as con:
            require(con, owner, 'register')
            return self.view(AgentDomain.owned(con, 'skills', ref, owner), body=True)

    def update(self, owner, ref, expected, payload, key):
        revision(expected); self.validate(payload)
        def perform(con):
            row = self.active(con, owner, ref)
            if row['revision'] != expected:
                raise Conflict('Skill revision changed')
            con.execute('UPDATE skills SET name=?,description=?,instructions=?,revision=revision+1,updated_at=? WHERE id=?',
                        (payload['name'], payload['description'], payload['instructions'], time.time(), ref))
            return self.view(AgentDomain.owned(con, 'skills', ref, owner), body=True)
        return Products(self.store).mutation(owner, 'skill-update:' + ref, key, {'expected_revision': expected, **payload}, 'register', perform)

    def publish(self, owner, ref, expected, key):
        revision(expected)
        def perform(con):
            row = self.active(con, owner, ref)
            if row['revision'] != expected:
                raise Conflict('Skill revision changed')
            content = self.content(row); self.validate(content)
            old = con.execute('SELECT id FROM skill_versions WHERE skill_id=? AND skill_revision=?', (ref, expected)).fetchone()
            if old:
                return self.view(self.checked_version(con, owner, old['id']))
            count = con.execute('SELECT count(*) FROM skill_versions WHERE skill_id=?', (ref,)).fetchone()[0]
            if count >= 32:
                raise Quota('Skill retained version capacity exceeded')
            vid = identifier('skillver'); digest = hashlib.sha256(canonical(content, 12000).encode()).hexdigest()
            con.execute("INSERT INTO skill_versions VALUES(?,?,?,?,?,?,?,?,?,'ACTIVE',?)",
                        (vid, owner, ref, count + 1, expected, row['name'], row['description'], row['instructions'], digest, time.time()))
            return self.view(self.checked_version(con, owner, vid))
        return Products(self.store).mutation(owner, 'skill-publish:' + ref, key, {'expected_revision': expected}, 'publish', perform, also_require=('register',))

    def versions(self, owner, ref):
        with self.store.tx() as con:
            require(con, owner, 'register'); AgentDomain.owned(con, 'skills', ref, owner)
            ids = con.execute('SELECT id FROM skill_versions WHERE skill_id=? ORDER BY version DESC LIMIT 32', (ref,)).fetchall()
            return [self.view(self.checked_version(con, owner, r['id'])) for r in ids]

    def version(self, owner, ref):
        with self.store.tx() as con:
            require(con, owner, 'register')
            return self.view(self.checked_version(con, owner, ref), body=True)

    def document(self, owner, ref):
        row = self.version(owner, ref)
        def scalar(value):
            return json.dumps(value, ensure_ascii=False).replace('\x85', '\\u0085').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
        text = '---\nname: ' + scalar(row['name']) + '\ndescription: ' + scalar(row['description']) + '\n---\n\n' + row['instructions']
        return {'path': row['name'] + '/SKILL.md', 'media_type': 'text/markdown; charset=utf-8', 'content': text,
                'content_sha256': row['content_sha256'], 'document_sha256': hashlib.sha256(text.encode()).hexdigest(), 'state': row['state']}

    def archive(self, owner, ref, expected, key):
        revision(expected)
        def perform(con):
            row = self.active(con, owner, ref)
            if row['revision'] != expected:
                raise Conflict('Skill revision changed')
            con.execute("UPDATE skills SET state='ARCHIVED',revision=revision+1,updated_at=? WHERE id=?", (time.time(), ref))
            return self.view(AgentDomain.owned(con, 'skills', ref, owner))
        return Products(self.store).mutation(owner, 'skill-archive:' + ref, key, {'expected_revision': expected}, 'register', perform)

    def revoke(self, owner, ref, key):
        def perform(con):
            self.checked_version(con, owner, ref)
            con.execute("UPDATE skill_versions SET state='REVOKED' WHERE id=?", (ref,))
            return self.view(self.checked_version(con, owner, ref))
        return Products(self.store).mutation(owner, 'skill-revoke:' + ref, key, {}, 'publish', perform, also_require=('register',))
