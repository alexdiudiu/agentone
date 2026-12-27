"""Tenant boundary helpers.

A tenant is the deployment/organization boundary (isolation, quota, billing).
An owner is still the user inside that tenant who owns a resource.  Every
resource table carries ``tenant_id`` with a safe default so a later
multi-tenant rollout adds membership/RBAC tables and tenant routing instead of
a data migration.  The single-tenant deployment therefore runs unchanged.
"""
import os
import re

from . import config

TENANT_ID = config.TENANT_ID
APP_ROLE = os.environ.get("AGENTONE_DB_APP_ROLE", "agentone_app")


class TenantDenied(Exception):
    """A resource belongs to another tenant."""

PRODUCT_TABLES = (
    "platform_users",
    "platform_agents", "agent_drafts", "agent_versions", "agent_publications",
    "agent_deployments", "agent_service_revisions", "release_tickets", "service_candidates",
    "session_stores", "projects", "sandbox_services", "sandbox_service_versions", "agent_sessions",
    "agent_turns", "agent_executions", "agent_steps", "agent_tool_calls",
    "agent_execution_events", "customer_applications", "application_deployments",
    "application_credentials", "application_http_limits", "application_ui_profiles", "session_files",
    "session_file_versions", "workspace_artifacts", "workspace_staging", "workspace_storage_audits",
    "model_connections", "audit_events", "usage_events", "tool_approvals",
    "end_user_access_tokens", "memory_instances", "owner_quotas",
    "tenant_limits",
    "notification_channels", "service_scaling_policies",
)

CAPABILITY_TABLES = (
    "sandbox_templates", "sandbox_template_versions", "skills", "skill_versions", "tools", "tool_versions", "tool_sessions", "tool_invocations", "knowledge_bases", "knowledge_documents", "knowledge_versions",
    "knowledge_ingestions", "knowledge_chunks",
    "knowledge_upload_staging", "memory_items", "memory_facts",
    "memory_events", "memory_fact_changes", "memory_generations",
    "mcp_services", "mcp_servers", "mcp_calls", "external_mcp_calls",
    "runtime_pool_entries",
)

IMAGE_TABLES = (
    "image_repositories", "image_versions", "image_credentials",
    "registry_accounts", "image_captures",
)

LEDGER_TABLES = ("ledger_jobs", "ledger_effects", "ledger_events",
                 "ledger_observations")


def ensure_columns(con, tables=None):
    """Add the tenant column idempotently; safe to run on every startup."""
    for table in tables or (PRODUCT_TABLES + CAPABILITY_TABLES + IMAGE_TABLES):
        con.run(
            "ALTER TABLE IF EXISTS %s ADD COLUMN IF NOT EXISTS "
            "tenant_id TEXT NOT NULL DEFAULT 'default'" % table)


def ensure_app_role(con, role=None):
    """Create the non-superuser application role and grant DML privileges.

    RLS is bypassed for superusers; the API/worker set this role per
    transaction so tenant policies actually apply.
    """
    role = str(role or APP_ROLE)
    if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$", role):
        raise ValueError("invalid application role name")
    if not con.run("SELECT 1 FROM pg_roles WHERE rolname=:r", r=role):
        con.run('CREATE ROLE "%s" NOLOGIN' % role)
    con.run('GRANT USAGE ON SCHEMA public TO "%s"' % role)
    con.run('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public '
            'TO "%s"' % role)
    con.run('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO "%s"'
            % role)
    con.run('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT '
            'SELECT,INSERT,UPDATE,DELETE ON TABLES TO "%s"' % role)
    con.run('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE,SELECT '
            'ON SEQUENCES TO "%s"' % role)


def enable_rls(con):
    """Row-level tenant isolation for every table with a tenant_id column."""
    con.run("""DO $$
DECLARE t record;
BEGIN
  FOR t IN SELECT table_name FROM information_schema.columns
            WHERE table_schema='public' AND column_name='tenant_id'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t.table_name);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t.table_name);
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='public'
                    AND tablename=t.table_name AND policyname='tenant_isolation') THEN
      EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''app.tenant_id'', true)) WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true))', t.table_name);
    END IF;
  END LOOP;
END $$;""")


def bootstrap_tenant(con):
    """Ensure the default tenant exists and default-tenant users are members.

    Users whose home tenant is a different tenant are deliberately excluded:
    their membership rows belong to that tenant, and adding them here would
    blur the boundary (and create inert "members" of default).
    """
    con.run("""INSERT INTO tenants(id,name,state)
                  VALUES(:t,'默认租户','ACTIVE')
               ON CONFLICT (id) DO NOTHING""", t=TENANT_ID)
    con.run("""INSERT INTO tenant_members(tenant_id,user_id,role)
                  SELECT :t,id,role FROM platform_users
               WHERE tenant_id=:t
               ON CONFLICT (tenant_id,user_id) DO NOTHING""", t=TENANT_ID)


def principal(user, tenant_id=None):
    """Attach the tenant boundary to an authenticated principal."""
    if not user:
        return None
    result = dict(user)
    result["tenant_id"] = tenant_id or TENANT_ID
    return result


def of(user):
    """Tenant id for a principal or row; single-tenant default otherwise."""
    if isinstance(user, dict):
        return user.get("tenant_id") or TENANT_ID
    return TENANT_ID


def authorize(principal_user, row):
    """Tenant gate for a loaded row; owner checks stay in the caller."""
    if not isinstance(row, dict):
        return True
    row_tenant = row.get("tenant_id")
    if row_tenant not in (None, of(principal_user)):
        raise TenantDenied("resource belongs to another tenant")
    return True
