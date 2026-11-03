"""Immutable publication bindings, with per-execution checks and legacy isolation."""
import hashlib
import json
from pathlib import Path

from .agent_domain import AgentDomain, Missing, packed
from .db import Conflict
from .harness_contract import catalog, compile_manifest, digest
from .infra_configuration import match_template
from .infra_control import fresh
from .infra_registry import InfraRegistry
from .products import Denied, require

SCHEMA = '''
CREATE TABLE IF NOT EXISTS publication_harness(
 publication_id TEXT PRIMARY KEY REFERENCES conversation_publications(id),
 owner TEXT NOT NULL REFERENCES users(id),binding_json TEXT NOT NULL,binding_sha256 TEXT NOT NULL);
'''
RUNTIME_FILES = ('conversation_runner.py', 'conversation_protocol.py', 'model_protocol_v2.py', 'capability_client_v2.py')


def runtime_fingerprints():
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in RUNTIME_FILES}


def template_fingerprint(template):
    fields = ('id', 'provider_id', 'name', 'version', 'runtime_kind', 'purpose', 'image_digest', 'profile_ref', 'network_policy', 'cpu', 'memory_mb')
    return digest({k: template[k] for k in fields})


def enabled_main(con, template_id):
    template = InfraRegistry.template(con, template_id)
    provider = InfraRegistry.provider(con, template['provider_id'])
    binding = con.execute('SELECT * FROM infra_backend_bindings WHERE runtime_kind=?', (template['runtime_kind'],)).fetchone()
    if template['purpose'] != 'agent' or template['state'] != 'READY' or provider['state'] != 'ACTIVE':
        raise Conflict('Main Agent template is not available')
    if not binding or binding['provider_id'] != provider['id'] or binding['template_id'] != template_id:
        raise Conflict('Main template is not the enabled backend binding')
    match_template(template)
    fresh(con, provider)
    return {'provider_id': provider['id'], 'template_id': template_id, 'runtime_kind': template['runtime_kind'],
            'template_sha256': template_fingerprint(template)}


def freeze(con, owner, version, loop, policy, selection, *, product_id=None):
    if type(selection) is not dict or set(selection) - {'declaration', 'template_id', 'managed_templates','browser_policy','skill_version_ids','knowledge_version_ids','memory_namespace_id'} or not {'declaration','template_id'} <= set(selection):
        raise ValueError('Invalid Harness binding fields')
    compiled = compile_manifest(selection['declaration'])
    expected = 'platform' if loop == 'standard' else 'agent'
    if compiled['loop_owner'] != expected:
        raise ValueError('Harness does not match Agent loop ownership')
    dependency = AgentDomain.version_dependency(con, version['id'])
    if dependency['dependency_profile'] != compiled['manifest']['dependency_profile']:
        raise ValueError('Harness does not match Agent dependencies')
    operations = {item['capability_id']: item['operations'] for item in compiled['manifest']['capabilities']}
    if (sorted(policy['memory_operations']) != operations.get('memory', []) or
        sorted(policy['mcp_tools']) != operations.get('mcp', []) or
        policy['model'] != ('model' in operations)):
        raise ValueError('Publication policy differs from Harness declaration')
    for permission in compiled['required_permissions']:
        if permission != 'invoke':
            require(con, owner, permission)
    main = enabled_main(con, selection['template_id'])
    if policy['runtime_kind'] != main['runtime_kind']:
        raise ValueError('Select the explicit runtime kind of the main template')
    from .managed_contract import freeze as freeze_managed
    managed = freeze_managed(con, owner, compiled, main, selection.get('managed_templates', {}),selection.get('browser_policy'))
    from .mcp_remote_bindings import freeze as freeze_remote
    remote=freeze_remote(con,owner,compiled)
    from .long_memory_bindings import freeze as freeze_memory
    long_memory=freeze_memory(con,owner,compiled,product_id)
    if 'memory_namespace_id' in selection and (not long_memory or selection['memory_namespace_id']!=long_memory['namespace_id']):
        raise Conflict('Selected Memory resource is not the current owner and Agent namespace')
    from .skill_bindings import freeze as freeze_skills
    skills=freeze_skills(con,owner,selection.get('skill_version_ids',[]),loop)
    from .business_bindings import freeze as freeze_business
    business=freeze_business(con,owner,compiled)
    from .knowledge_bindings import freeze as freeze_knowledge
    knowledge=freeze_knowledge(con,owner,compiled,selection.get('knowledge_version_ids',[]))
    return compiled | ({'business_mcp':business} if business else {}) | ({'knowledge':knowledge} if knowledge else {}) | ({'skills':skills} if skills else {}) | ({'memory_longterm':long_memory} if long_memory else {}) | ({'remote_mcp':remote} if remote else {}) | ({'managed': managed} if managed else {}) | {'binding_state': 'RESOLVED', 'catalog': catalog(), 'main': main,
                       'agent_version_id': version['id'], 'agent_sha256': version['sha256'],
                       'runtime_fingerprints': runtime_fingerprints()}


def persist(con, owner, publication_id, bundle):
    con.execute('INSERT INTO publication_harness VALUES(?,?,?,?)',
                (publication_id, owner, packed(bundle, 45000), digest(bundle)))


def load(con, owner, publication_id, *, check_runtime=True):
    row = con.execute('SELECT * FROM publication_harness WHERE publication_id=?', (publication_id,)).fetchone()
    if row is None:
        return None
    if row['owner'] != owner:
        raise Missing('Harness publication not found')
    bundle = json.loads(row['binding_json'])
    if digest(bundle) != row['binding_sha256']:
        raise Conflict('Harness binding integrity failed')
    compiled = compile_manifest(bundle['manifest'], catalog_snapshot=bundle['catalog'])
    for key in ('manifest_sha256', 'loop_owner', 'required_permissions', 'model_tools', 'limits'):
        if compiled[key] != bundle[key]:
            raise Conflict('Harness binding declaration mismatch')
    if check_runtime:
        from .runtime_assets import select
        select(bundle['runtime_fingerprints'])
    template = InfraRegistry.template(con, bundle['main']['template_id'])
    if template_fingerprint(template) != bundle['main']['template_sha256']:
        raise Conflict('Pinned main template content changed')
    version = AgentDomain.owned(con, 'agent_versions', bundle['agent_version_id'], owner)
    if version['sha256'] != bundle['agent_sha256']:
        raise Conflict('Pinned Harness Agent version changed')
    from .managed_contract import validate
    validate(con, owner, bundle.get('managed'), runtime=check_runtime)
    from .mcp_remote_bindings import validate as validate_remote
    validate_remote(con,owner,bundle,runtime=check_runtime)
    from .long_memory_bindings import validate as validate_memory
    validate_memory(con,owner,bundle,runtime=check_runtime)
    from .skill_bindings import validate as validate_skills
    validate_skills(con,owner,bundle.get('skills',[]),runtime=check_runtime)
    from .knowledge_bindings import validate as validate_knowledge
    validate_knowledge(con,owner,bundle,runtime=check_runtime)
    from .business_bindings import validate as validate_business
    validate_business(con,owner,bundle,runtime=check_runtime)
    return bundle | {'binding_sha256': row['binding_sha256']}


def describe(bundle):
    from .skill_bindings import describe as describe_skills
    return {k: bundle[k] for k in ('binding_sha256', 'manifest', 'manifest_sha256', 'loop_owner', 'main', 'limits')} | ({'business_mcp':bundle['business_mcp']} if bundle.get('business_mcp') else {}) | ({'knowledge':bundle['knowledge']} if bundle.get('knowledge') else {}) | ({'skills':describe_skills(bundle['skills'])} if bundle.get('skills') else {}) | ({'managed': bundle['managed']} if bundle.get('managed') else {}) | ({'remote_mcp':bundle['remote_mcp']} if bundle.get('remote_mcp') else {}) | ({'memory_longterm':bundle['memory_longterm']} if bundle.get('memory_longterm') else {})


def operations(bundle, kind):
    return next((item['operations'] for item in bundle['manifest']['capabilities'] if item['capability_id'] == kind), []) if bundle else []


def check_publication(con, owner, pub, *, allocation=True):
    bundle = load(con, owner, pub['id'])
    if bundle is None:
        return None
    if bundle.get('memory_longterm') and bundle['memory_longterm']['agent_id']!=pub['product_id']:raise Conflict('Long-term Memory publication Agent changed')
    if bundle['agent_version_id'] != pub['version_id'] or bundle['loop_owner'] != ('platform' if pub['snapshot']['loop'] == 'standard' else 'agent'):
        raise Conflict('Harness publication version or Loop changed')
    for permission in bundle['required_permissions']:
        require(con, owner, permission)
    if allocation and enabled_main(con, bundle['main']['template_id']) != bundle['main']:
        raise Conflict('Pinned main template changed')
    if allocation:
        from .managed_contract import validate
        validate(con, owner, bundle.get('managed'), allocation=True)
    return bundle


def execution_bundle(con, execution):
    request = json.loads(execution['request_json'])
    marker = request.get('_conversation', {})
    refs = request.get('_agent', {})
    if not marker:
        if refs.get('harness_sha256'):
            raise Conflict('Harness execution conversation is missing')
        return None
    conversation = AgentDomain.owned(con, 'conversations', marker.get('conversation_id'), execution['user_id'])
    row = AgentDomain.owned(con, 'conversation_publications', conversation['publication_id'], execution['user_id'])
    pub = row | {'snapshot': json.loads(row['snapshot_json'])}
    bundle = check_publication(con, execution['user_id'], pub, allocation=False)
    if bundle is None:
        if refs.get('harness_sha256'):
            raise Conflict('Legacy execution cannot supply Harness identity')
        return None
    if refs.get('harness_sha256') != bundle['binding_sha256'] or refs.get('service_revision_id') != conversation['revision_id']:
        raise Conflict('Execution Harness identity mismatch')
    main = bundle['main']
    plan = request.get('_plan', {})
    if plan.get('registry_provider_id') != main['provider_id'] or plan.get('registry_template_id') != main['template_id']:
        raise Conflict('Execution main template differs from publication')
    from .capabilities import Capabilities
    from .external_capabilities import ExternalCapabilities
    revision = conversation['revision_id']
    for kind in ('memory', 'mcp', 'model'):
        allowed = operations(bundle, kind)
        if kind == 'memory':
            binding = Capabilities.binding(con, revision)
            row = con.execute('SELECT state FROM memory_bindings WHERE revision_id=?', (revision,)).fetchone()
            if binding and allowed:
                namespace = AgentDomain.owned(con, 'memory_namespaces', binding['namespace_id'], execution['user_id'])
                if namespace['state'] != 'ACTIVE':
                    raise Denied('Harness Memory namespace revoked')
        else:
            binding = ExternalCapabilities.binding(con, revision, kind)
            row = con.execute('SELECT state FROM external_bindings WHERE revision_id=? AND kind=?', (revision, kind)).fetchone()
        if bool(binding) != bool(allowed) or refs.get(kind + '_binding') != binding:
            raise Conflict('Harness capability binding changed')
        if binding and (not row or row['state'] != 'ACTIVE'):
            raise Denied('Harness capability binding revoked')
        if kind == 'memory' and binding and sorted(binding['operations']) != allowed:
            raise Conflict('Harness Memory operations changed')
        if kind == 'mcp' and binding and sorted(binding['tools']) != allowed:
            raise Conflict('Harness MCP tools changed')
    if bundle.get('memory_longterm'):
        from .long_memory_bindings import execution_binding
        execution_binding(con,execution,bundle)
    elif refs.get('memory_longterm_binding'):
        raise Conflict('Unselected long-term Memory execution binding')
    return bundle


def guest_description(bundle):
    return {'binding_sha256': bundle['binding_sha256'], 'allowed_tools': [tool['name'] for tool in bundle['model_tools']],
            'workspace_operations': operations(bundle, 'workspace')}


def imported_files(bundle, files):
    return files if bundle is None or set(operations(bundle, 'workspace')) & {'read_file', 'summarize_csv'} else {}


def eligible_templates(con):
    result = []
    for row in con.execute('SELECT template_id FROM infra_backend_bindings ORDER BY runtime_kind').fetchall():
        try:
            main = enabled_main(con, row['template_id'])
            template = InfraRegistry.template(con, row['template_id'])
            result.append({k: template[k] for k in ('id', 'name', 'version', 'runtime_kind', 'cpu', 'memory_mb')} | {'template_sha256': main['template_sha256']})
        except (Conflict, ValueError):
            continue
    return result


def eligible_browser_templates(con,owner):
    from .browser_published import IMPLEMENTATION,PROFILE
    from .managed_contract import IMPLEMENTATIONS
    from .resource_ledger import ResourceLedger
    from .harness_contract import CAPABILITIES
    definition=IMPLEMENTATIONS.get(IMPLEMENTATION)
    if not definition or CAPABILITIES['browser']['state']!='implemented' or CAPABILITIES['browser']['implementation_id']!=IMPLEMENTATION:return []
    try:require(con,owner,'capability:browser')
    except Denied:return []
    result=[]
    for row in con.execute("SELECT id FROM infra_template_versions WHERE purpose='browser' AND state='READY' ORDER BY id"):
        try:
            template=ResourceLedger.template(con,row['id'])
            match_template(template)
            if template['profile_ref']!=PROFILE['profile_ref'] or definition.get('profile_ref')!=template['profile_ref']:continue
            result.append({k:template[k] for k in ('id','name','version','runtime_kind','cpu','memory_mb')})
        except (Conflict,ValueError):continue
    return result


def eligible_code_templates(con,owner):
    from .code_adapter import PROFILE
    from .managed_contract import IMPLEMENTATIONS
    from .resource_ledger import ResourceLedger
    from .harness_contract import CAPABILITIES
    cap=CAPABILITIES['code_execution'];definition=IMPLEMENTATIONS.get('code-managed-v1')
    if cap['state']!='implemented' or cap['implementation_id']!='code-managed-v1' or not definition or definition.get('purpose')!='code' or definition.get('profile_ref')!=PROFILE['profile_ref']:return []
    try:require(con,owner,'capability:code')
    except Denied:return []
    result=[]
    for row in con.execute("SELECT id FROM infra_template_versions WHERE purpose='code' AND state='READY' ORDER BY id"):
        try:
            template=ResourceLedger.template(con,row['id']);match_template(template)
            if template['profile_ref']!=PROFILE['profile_ref']:continue
            result.append({k:template[k] for k in ('id','name','version','runtime_kind','cpu','memory_mb')})
        except (Conflict,ValueError):continue
    return result


def eligible_remote_connections(con,owner):
    from .mcp_remote_bindings import BACKENDS,PERMISSION
    from .mcp_remote_contract import CONNECTION_ID
    from .harness_contract import CAPABILITIES
    cap=CAPABILITIES['mcp_remote'];backend=BACKENDS.get(CONNECTION_ID)
    if cap['state']!='implemented' or cap['implementation_id']!='mcp-remote-v1' or backend is None:return []
    try:require(con,owner,PERMISSION)
    except Denied:return []
    if backend.connection.public()['connection_id']!=CONNECTION_ID:return []
    return [{'connection_id':CONNECTION_ID,'operations':sorted(cap['model_tools'])}]
