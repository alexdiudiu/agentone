"""Authenticated principal with an explicit tenant boundary.

Tenant is the deployment/organization boundary; the owner is the user inside
that tenant.  The class subclasses ``dict`` so existing handlers that read
``user["id"]`` keep working while new code uses the typed attributes.
"""
from . import config, tenancy

TENANT_ID = config.TENANT_ID


class Principal(dict):
    def __init__(self, kind, tenant_id, user_id=None, role="user",
                 username="", **extra):
        super().__init__(id=user_id, user_id=user_id, tenant_id=tenant_id,
                         role=role, username=username, kind=kind, **extra)
        self.kind = kind
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.role = role
        self.username = username

    @classmethod
    def from_user(cls, user):
        if not user:
            return None
        return cls("user", user.get("tenant_id") or TENANT_ID,
                   user_id=user.get("id"), role=user.get("role") or "user",
                   username=user.get("username") or "")

    @classmethod
    def from_workload(cls, payload):
        return cls("workload", payload.get("tenant_id") or TENANT_ID,
                   user_id=payload.get("t"), role="workload",
                   tenant_id_scope=payload.get("t"))

    @property
    def is_admin(self):
        return self.kind == "user" and self.role == "admin"

    def owns(self, row):
        """Tenant + owner gate for a loaded resource row."""
        if not row:
            return False
        tenant = row.get("tenant_id")
        if tenant is not None and tenant != self.tenant_id:
            return False
        if self.is_admin or self.kind == "workload":
            return True
        owner = row.get("owner_id") or row.get("user_id")
        return owner is not None and owner == self.user_id

    def authorize(self, row):
        if not self.owns(row):
            raise tenancy.TenantDenied("resource belongs to another tenant")
        return row


def from_user(user):
    return Principal.from_user(user)


def from_workload(payload):
    return Principal.from_workload(payload)
