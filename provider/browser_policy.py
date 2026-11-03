"""Pure publication policy normalization. No DNS is resolved at publication time."""
from .browser_egress import allowed_hosts

CONTRACT = 'https-hosts-v1'


class PolicyDenied(ValueError):
    """Definite refusal before any navigation; safe to consume a tool sequence."""


def normalize(value):
    if type(value) is not dict or set(value) != {'allowed_hosts'} or type(value['allowed_hosts']) is not list:
        raise ValueError('Browser policy requires only allowed_hosts')
    return {'allowed_hosts':sorted(allowed_hosts(value['allowed_hosts']))}
