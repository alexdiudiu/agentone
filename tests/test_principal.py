"""Tenant principal: typed attributes and owner/tenant gates."""

import pytest

from agentone import tenancy
from agentone.principal import Principal


def test_user_principal_keeps_dict_compatibility():
    principal = Principal.from_user({"id": "u1", "username": "alice",
                                     "role": "user"})
    assert principal["id"] == "u1"
    assert principal.user_id == "u1"
    assert principal.tenant_id == tenancy.TENANT_ID
    assert principal.kind == "user"
    assert principal.is_admin is False


def test_owns_same_tenant_and_owner_but_not_other_tenant():
    principal = Principal.from_user({"id": "u1", "role": "user"})
    assert principal.owns({"owner_id": "u1", "tenant_id": tenancy.TENANT_ID})
    assert not principal.owns({"owner_id": "u2", "tenant_id": tenancy.TENANT_ID})
    assert not principal.owns({"owner_id": "u1", "tenant_id": "other"})
    with pytest.raises(tenancy.TenantDenied):
        principal.authorize({"owner_id": "u1", "tenant_id": "other"})


def test_admin_can_cross_owner_but_not_tenant():
    admin = Principal.from_user({"id": "a1", "role": "admin"})
    assert admin.owns({"owner_id": "u2", "tenant_id": tenancy.TENANT_ID})
    assert not admin.owns({"owner_id": "u2", "tenant_id": "other"})
