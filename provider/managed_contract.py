"""Host-owned managed implementations. Empty until concrete adapters pass review."""
from .db import Conflict
from .harness_contract import digest
from .infra_registry import InfraRegistry
from .products import require
from .resource_ledger import ResourceLedger

IMPLEMENTATIONS = {}
PERMISSIONS = {'browser': 'capability:browser', 'code_execution': 'capability:code'}
PURPOSES = {'browser': 'browser', 'code_execution': 'code'}


def freeze(con, owner, compiled, main, templates, browser_policy=None):
    selected = {x['capability_id']: x for x in compiled['manifest']['capabilities'] if x['capability_id'] in PURPOSES}
    if browser_policy is not None and 'browser' not in selected:
        raise ValueError('Browser policy requires a Browser declaration')
    if type(templates) is not dict or set(templates) != set(selected):
        raise ValueError('Select exactly one template for each declared managed capability')
    if any(type(ref) is not str or not ref.startswith('template-') or len(ref)>80 for ref in templates.values()):
        raise ValueError('Invalid managed template reference')
    if not selected:
        return None
    bindings = {}
    main_template = InfraRegistry.template(con, main['template_id'])
    cpu, memory = main_template['cpu'], main_template['memory_mb']
    for kind, selection in selected.items():
        from .capability_services import require_enabled
        require_enabled(con,kind)
        definition = IMPLEMENTATIONS.get(selection['implementation_id'])
        if not definition or definition['purpose'] != PURPOSES[kind] or not set(selection['operations']) <= set(definition['operations']):
            raise ValueError('Managed implementation is not available')
        require(con, owner, PERMISSIONS[kind])
        template = ResourceLedger.template(con, templates[kind])
        if template['purpose'] != PURPOSES[kind]:
            raise ValueError('Managed template purpose mismatch')
        if definition.get('profile_ref') and template['profile_ref']!=definition['profile_ref']:
            raise ValueError('Managed template does not match the implementation profile')
        bindings[kind] = {'implementation': definition, 'implementation_id': selection['implementation_id'],
                          'template_id': template['id'], 'provider_id': template['provider_id'],
                          'template_sha256': ResourceLedger.template_digest(template), 'operations': selection['operations']}
        if kind=='browser':
            from .browser_policy import CONTRACT, normalize
            if definition.get('policy_contract')==CONTRACT:
                bindings[kind]['browser_policy']=normalize(browser_policy)
            elif browser_policy is not None:
                raise ValueError('This Browser implementation does not accept a URL policy')
        cpu += template['cpu']
        memory += template['memory_mb']
    from .planner import budget
    limits = budget()
    if cpu > min(64, limits['cpu']) or memory > min(262144, limits['memory_mb']):
        raise ValueError('Managed publication exceeds the platform resource budget')
    value = {'bindings': bindings, 'budget': {'cpu': cpu, 'memory_mb': memory, 'max_children': len(bindings)}}
    return value | {'sha256': digest(value)}


def validate(con, owner, managed, *, runtime=True, allocation=False):
    if not managed:
        return
    if managed['sha256'] != digest({k:v for k,v in managed.items() if k != 'sha256'}):
        raise Conflict('Managed binding integrity failed')
    for kind, binding in managed['bindings'].items():
        if runtime:
            from .capability_services import require_enabled
            require_enabled(con,kind)
        from .browser_policy import CONTRACT, normalize
        expects_policy=kind=='browser' and binding['implementation'].get('policy_contract')==CONTRACT
        if expects_policy:
            if normalize(binding.get('browser_policy'))!=binding['browser_policy']:
                raise Conflict('Browser policy is not canonical')
        elif 'browser_policy' in binding:
            raise Conflict('Browser policy does not match the implementation')
        template = InfraRegistry.template(con, binding['template_id'])
        if ResourceLedger.template_digest(template) != binding['template_sha256'] or template['purpose'] != PURPOSES[kind]:
            raise Conflict('Pinned managed template changed')
        if runtime:
            require(con, owner, PERMISSIONS[kind])
            if IMPLEMENTATIONS.get(binding['implementation_id']) != binding['implementation']:
                raise Conflict('Pinned managed implementation unavailable')
        if allocation:
            ResourceLedger.template(con, binding['template_id'])
