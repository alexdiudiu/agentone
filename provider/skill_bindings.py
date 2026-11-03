"""Pinned skill text augments instructions, never capability grants."""
from .skills import Skills
from .db import Conflict
from .conversation_protocol import text, SYSTEM_BYTES


def references(ids):
    if type(ids) is not list or len(ids) > 3 or any(type(x) is not str or not x.startswith('skillver-') or len(x) > 80 for x in ids) or len(set(ids)) != len(ids):
        raise ValueError('Select at most three distinct skill versions')


def freeze(con, owner, ids, loop):
    references(ids)
    if ids and loop != 'standard':
        raise ValueError('Automatic skill loading requires the standard Loop')
    return [{k: row[k] for k in ('id', 'skill_id', 'version', 'name', 'description', 'instructions', 'content_sha256')}
            for row in (Skills.binding(con, owner, ref) for ref in ids)]


def validate(con, owner, skills, *, runtime):
    references([x['id'] for x in skills])
    if runtime:
        for item in skills:
            row = Skills.checked_version(con, owner, item['id'])
            if row['state'] != 'ACTIVE':
                raise Conflict('Pinned skill version revoked')
            if any(item[k] != row[k] for k in item):
                raise Conflict('Pinned skill version changed')


def compose(system, skills):
    result = system
    for item in skills:
        result += '\n\n## Skill: ' + item['name'] + ' (version ' + str(item['version']) + ')\n' + item['instructions']
    text(result, SYSTEM_BYTES, empty=True)
    return result


def describe(skills):
    return [{k: row[k] for k in ('id', 'skill_id', 'version', 'name', 'content_sha256')} for row in skills]
