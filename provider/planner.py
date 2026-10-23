"""Deterministic planning for server-owned trusted workloads."""
import os

KINDS = ('container', 'microvm', 'vm')
LEVELS = {'any': 0, 'dedicated_kernel': 1, 'full_system': 2}
STRENGTH = dict(zip(KINDS, range(3)))


class PlanningError(ValueError):
    pass


def disabled_backends():
    values = set(filter(None, os.environ.get('PROVIDER_DISABLED_BACKENDS', '').split(',')))
    if not values.issubset(KINDS):
        raise RuntimeError('Invalid disabled backend configuration')
    return values


def budget():
    # One serial Worker is the current verified execution model.
    return {'max_active': 1, 'cpu': _positive('PROVIDER_CPU_BUDGET', 3),
            'memory_mb': _positive('PROVIDER_MEMORY_BUDGET_MB', 3072),
            'per_user': 1, 'per_backend': 1}


def _positive(name, default):
    value = int(os.environ.get(name, default))
    if value <= 0:
        raise RuntimeError('Invalid task budget configuration')
    return value


def plan(request):
    from .adapter import IMAGE
    from .cube import CUBE_IMAGE, FINGERPRINT, TEMPLATE
    from .vm import BASE_HASH, VM_MEMORY_MB
    requested = request.get('runtime_kind', 'container')
    isolation = request.get('required_isolation', 'any')
    if requested not in (*KINDS, 'auto') or isolation not in LEVELS:
        raise PlanningError('Unsupported runtime or isolation requirement')
    if request.get('task_kind') == 'byo_agent':
        if requested == 'container':
            if isolation != 'any':
                raise PlanningError('Container shares the host kernel')
            from .container_trust import require
            try:
                require(request.get('_container_approval'),request.get('_agent'))
            except ValueError as error:
                raise PlanningError(str(error)) from None
        elif LEVELS[isolation] < 1:
            raise PlanningError('BYO Agent requires an independent guest kernel')
    disabled = disabled_backends()
    candidates = []
    for kind in KINDS:
        reason = ('disabled_by_operator' if kind in disabled else
                  'isolation_requirement' if STRENGTH[kind] < LEVELS[isolation] else
                  'manual_selection' if requested != 'auto' and requested != kind else None)
        candidates.append({'runtime_kind': kind, 'eligible': reason is None, 'excluded_reason': reason})
    selected = next((x['runtime_kind'] for x in candidates if x['eligible']), None)
    if selected is None:
        raise PlanningError('No compatible enabled runtime')
    micro, vm = selected == 'microvm', selected == 'vm'
    return {'runtime_kind': selected, 'requested_runtime_kind': requested,
            'required_isolation': isolation, 'planner_version': 'rules-v1', 'candidates': candidates,
            'template': TEMPLATE if micro else ('ubuntu-minimal-vm-v1' if vm else 'csv-summary-v1'),
            'image': CUBE_IMAGE if micro else ('ubuntu-minimal-24.04@sha256:' + BASE_HASH if vm else IMAGE),
            'template_fingerprint': FINGERPRINT if micro else None,
            'cpu': 2 if micro else 1, 'memory_mb': 2000 if micro else (VM_MEMORY_MB if vm else 512),
            'disk_gib': 4 if vm else None, 'network': 'deny-all-egress' if micro else 'none',
            'lease_seconds': 600, 'timeout_seconds': request['timeout_seconds'],
            'selection_reason': ('自动按任务隔离要求选择 ' if requested == 'auto' else '用户手动指定 ') + selected,
            'provider_revision': os.environ.get('PROVIDER_REVISION', 'dev')}
