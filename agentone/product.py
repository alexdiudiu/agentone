"""Batch A product layer: agents, versions, deployments, sessions, turns, workspace.

Uses the same PostgreSQL ledger as the task platform.  It deliberately keeps
the legacy product semantics (immutable publication, session pinned to a
version, owner isolation) while replacing SQLite/single-node state.
"""
from contextlib import nullcontext
import hashlib
import logging
import json
import re
import secrets
import time
import urllib.request
import uuid

from . import config
from .lifecycle import (LifecycleError as ProductError, lock_owner,
                        require_active, validate_bindings)
from provider.task_ledger import StaleFence, _effective_tenant

log = logging.getLogger("agentone.product")


class AdmissionRejected(ProductError):
    def __init__(self, message, code="ADMISSION_REJECTED", retry_after=5):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after

TERMINAL = ('SUCCEEDED', 'FAILED', 'CANCELLED')

_UNSET = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_drafts (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  mode TEXT NOT NULL,
  system_prompt TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  source_sha256 TEXT,
  dependency_profile TEXT NOT NULL DEFAULT 'stdlib-v1',
  runtime_kind TEXT NOT NULL,
  model_connection_id TEXT,
  capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
  image_ref TEXT,
  image_digest TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(agent_id)
);
CREATE TABLE IF NOT EXISTS agent_versions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  seq INT NOT NULL,
  mode TEXT NOT NULL,
  system_prompt TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  source_sha256 TEXT,
  dependency_profile TEXT NOT NULL DEFAULT 'stdlib-v1',
  runtime_kind TEXT NOT NULL,
  model_connection_id TEXT,
  capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
  image_ref TEXT,
  image_digest TEXT,
  debug BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(agent_id, seq)
);
CREATE TABLE IF NOT EXISTS agent_publications (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  version_id TEXT NOT NULL REFERENCES agent_versions(id),
  state TEXT NOT NULL DEFAULT 'ONLINE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_deployments (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  publication_id TEXT NOT NULL REFERENCES agent_publications(id),
  active_version_id TEXT NOT NULL REFERENCES agent_versions(id),
  generation INT NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  endpoint_token_hash TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS skill_distributions (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  skill_version_id TEXT NOT NULL,
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(skill_version_id, deployment_id)
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  external_ref TEXT NOT NULL DEFAULT '',
  memory_scope_key TEXT NOT NULL DEFAULT '',
  workspace_key TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(deployment_id, name)
);
CREATE TABLE IF NOT EXISTS project_files (
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INT NOT NULL DEFAULT 0,
  object_key TEXT NOT NULL,
  artifact BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(project_id, name)
);
CREATE TABLE IF NOT EXISTS agent_identities (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  name TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  scopes JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(deployment_id)
);
ALTER TABLE agent_deployments ADD COLUMN IF NOT EXISTS identity_id TEXT;
CREATE TABLE IF NOT EXISTS agent_service_revisions (
  id TEXT PRIMARY KEY,
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  generation INT NOT NULL,
  publication_id TEXT NOT NULL REFERENCES agent_publications(id),
  version_id TEXT NOT NULL REFERENCES agent_versions(id),
  previous_revision_id TEXT REFERENCES agent_service_revisions(id),
  action TEXT NOT NULL,
  actor_user_id TEXT REFERENCES platform_users(id),
  reason TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(deployment_id, generation)
);
CREATE INDEX IF NOT EXISTS agent_service_revisions_deployment
  ON agent_service_revisions(deployment_id, generation DESC);
CREATE TABLE IF NOT EXISTS release_tickets (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id) ON DELETE CASCADE,
  publication_id TEXT,
  target_version_id TEXT NOT NULL,
  previous_revision_id TEXT,
  revision_id TEXT,
  action TEXT NOT NULL DEFAULT 'RELEASE',
  state TEXT NOT NULL DEFAULT 'RUNNING',
  traffic_percent INT NOT NULL DEFAULT 100,
  reason TEXT NOT NULL DEFAULT '',
  actor_user_id TEXT,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS release_tickets_deployment
  ON release_tickets(deployment_id, created_at DESC);
ALTER TABLE release_tickets ADD COLUMN IF NOT EXISTS recovery_protocol INT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS release_tickets_running
  ON release_tickets(tenant_id, created_at) WHERE state='RUNNING';
ALTER TABLE agent_deployments ADD COLUMN IF NOT EXISTS service_mode TEXT NOT NULL DEFAULT 'service';
ALTER TABLE agent_deployments ADD COLUMN IF NOT EXISTS memory_scope TEXT NOT NULL DEFAULT 'session';
CREATE TABLE IF NOT EXISTS session_stores (
  id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  deployment_id TEXT NOT NULL UNIQUE REFERENCES agent_deployments(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  store_type TEXT NOT NULL DEFAULT 'postgres',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  retention_days INT NOT NULL DEFAULT 0,
  quota_sessions INT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS session_stores_owner
  ON session_stores(owner_id, created_at DESC);
CREATE TABLE IF NOT EXISTS service_candidates (
  deployment_id TEXT PRIMARY KEY REFERENCES agent_deployments(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  source_version_id TEXT NOT NULL REFERENCES agent_versions(id),
  shadow_agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  model_connection_id TEXT,
  revision INT NOT NULL DEFAULT 1,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS customer_applications (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS application_ui_profiles (
  application_id TEXT PRIMARY KEY REFERENCES customer_applications(id),
  title TEXT NOT NULL DEFAULT '',
  welcome TEXT NOT NULL DEFAULT '',
  theme JSONB NOT NULL DEFAULT '{}'::jsonb,
  features JSONB NOT NULL DEFAULT '{}'::jsonb,
  allowed_origins TEXT[] NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS application_credentials (
  id TEXT PRIMARY KEY,
  application_id TEXT NOT NULL REFERENCES customer_applications(id),
  label TEXT NOT NULL DEFAULT '',
  token_hash TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS application_deployments (
  application_id TEXT NOT NULL REFERENCES customer_applications(id),
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(application_id, deployment_id)
);
CREATE TABLE IF NOT EXISTS application_http_limits (
  application_id TEXT PRIMARY KEY REFERENCES customer_applications(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL,
  minute BIGINT NOT NULL,
  used INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_sessions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES platform_agents(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  version_id TEXT NOT NULL REFERENCES agent_versions(id),
  application_id TEXT,
  end_user_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  revision INT NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at TIMESTAMPTZ
);
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS session_store_id TEXT REFERENCES session_stores(id);
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS project_id TEXT REFERENCES projects(id);
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS worker_workspace BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS agent_sessions_store
  ON agent_sessions(session_store_id, end_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS agent_sessions_project
  ON agent_sessions(project_id, created_at DESC);
CREATE TABLE IF NOT EXISTS agent_turns (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  application_id TEXT,
  end_user_id TEXT,
  seq INT NOT NULL,
  input_text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'QUEUED',
  job_id TEXT,
  assistant_message TEXT,
  result JSONB,
  checkpoint JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ,
  UNIQUE(session_id, seq)
);
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS checkpoint_seq INT NOT NULL DEFAULT 0;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS checkpoint_safe BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS resume_of TEXT;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS resume_checkpoint JSONB;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS pause_requested BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS loop_approval_id TEXT;
CREATE INDEX IF NOT EXISTS agent_turns_loop_approval ON agent_turns(loop_approval_id)
  WHERE loop_approval_id IS NOT NULL AND state='QUEUED';
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS admission_state TEXT NOT NULL DEFAULT 'NONE';
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS admission_queued_at TIMESTAMPTZ;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS admission_deadline TIMESTAMPTZ;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS admission_admitted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS agent_turns_admission_waiting
  ON agent_turns(admission_queued_at) WHERE admission_state='WAITING';
CREATE TABLE IF NOT EXISTS service_scaling_policies (
  deployment_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL DEFAULT 'default',
  owner_id TEXT NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  max_inflight INT NOT NULL DEFAULT 4,
  max_inflight_per_end_user INT NOT NULL DEFAULT 1,
  queue_limit INT NOT NULL DEFAULT 16,
  queue_timeout_seconds INT NOT NULL DEFAULT 120,
  revision INT NOT NULL DEFAULT 1,
  updated_by TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT service_scaling_positive CHECK (
    max_inflight BETWEEN 1 AND 10000 AND
    max_inflight_per_end_user BETWEEN 1 AND 10000 AND
    queue_limit BETWEEN 0 AND 100000 AND
    queue_timeout_seconds BETWEEN 1 AND 86400 AND
    max_inflight_per_end_user <= max_inflight)
);
CREATE UNIQUE INDEX IF NOT EXISTS agent_turns_resume_once
  ON agent_turns(resume_of) WHERE resume_of IS NOT NULL;
CREATE TABLE IF NOT EXISTS tool_approvals (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  parent_job_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  payload JSONB NOT NULL,
  payload_sha TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING',
  decided_by TEXT,
  decided_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS tool_approvals_loop_expiry ON tool_approvals(expires_at)
  WHERE kind='loop' AND state='PENDING';
CREATE INDEX IF NOT EXISTS tool_approvals_pending
  ON tool_approvals(owner_id, state, created_at DESC);
CREATE TABLE IF NOT EXISTS agent_executions (
  id TEXT PRIMARY KEY,
  turn_id TEXT NOT NULL REFERENCES agent_turns(id),
  job_id TEXT NOT NULL UNIQUE,
  runtime_kind TEXT NOT NULL,
  runtime_ref TEXT,
  version_id TEXT NOT NULL,
  application_id TEXT,
  end_user_id TEXT,
  state TEXT NOT NULL DEFAULT 'QUEUED',
  model_calls INT NOT NULL DEFAULT 0,
  input_tokens INT NOT NULL DEFAULT 0,
  output_tokens INT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_execution_events (
  id BIGSERIAL PRIMARY KEY,
  job_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_execution_events_job
  ON agent_execution_events(job_id, created_at);
CREATE TABLE IF NOT EXISTS agent_steps (
  id BIGSERIAL PRIMARY KEY,
  turn_id TEXT NOT NULL,
  job_id TEXT NOT NULL,
  step_no INT NOT NULL,
  model TEXT,
  input_tokens INT NOT NULL DEFAULT 0,
  output_tokens INT NOT NULL DEFAULT 0,
  finish_reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(turn_id, step_no)
);
CREATE TABLE IF NOT EXISTS agent_tool_calls (
  id BIGSERIAL PRIMARY KEY,
  turn_id TEXT NOT NULL,
  job_id TEXT NOT NULL,
  step_no INT NOT NULL,
  tool TEXT NOT NULL,
  status TEXT NOT NULL,
  duration_ms INT,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_tool_calls_turn
  ON agent_tool_calls(turn_id, step_no);
CREATE TABLE IF NOT EXISTS runtime_pool_entries (
  id TEXT PRIMARY KEY,
  pool_key TEXT NOT NULL,
  job_id TEXT NOT NULL UNIQUE,
  holder_worker TEXT NOT NULL,
  holder_fence BIGINT NOT NULL,
  state TEXT NOT NULL DEFAULT 'CREATING',
  runtime_ref TEXT UNIQUE,
  claimed_job_id TEXT UNIQUE,
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  profile TEXT NOT NULL DEFAULT 'default'
);
ALTER TABLE runtime_pool_entries ADD COLUMN IF NOT EXISTS profile TEXT NOT NULL DEFAULT 'default';
CREATE INDEX IF NOT EXISTS runtime_pool_available
  ON runtime_pool_entries(pool_key,state,expires_at);
CREATE TABLE IF NOT EXISTS cube_pool_targets (
  pool_key TEXT PRIMARY KEY,
  pool_name TEXT NOT NULL DEFAULT '',
  profile TEXT NOT NULL DEFAULT 'default',
  template TEXT NOT NULL DEFAULT '',
  template_fingerprint TEXT NOT NULL DEFAULT '',
  network_fingerprint TEXT NOT NULL DEFAULT '',
  desired INT NOT NULL DEFAULT 0,
  ready INT NOT NULL DEFAULT 0,
  pending INT NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cube_pool_targets_profile
  ON cube_pool_targets(profile);
CREATE TABLE IF NOT EXISTS workspace_storage_audits (
  bucket TEXT PRIMARY KEY,
  object_count BIGINT NOT NULL,
  referenced_count BIGINT NOT NULL,
  registered_unreferenced_count BIGINT NOT NULL,
  untracked_count BIGINT NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS workspace_staging (
  object_key TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'PENDING',
  expires_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '5 minutes',
  next_check_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '5 minutes',
  last_checked_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS workspace_staging_cleanup
  ON workspace_staging(next_check_at) WHERE state <> 'COMMITTED';
CREATE TABLE IF NOT EXISTS session_files (
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  name TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INT NOT NULL,
  revision INT NOT NULL,
  version INT NOT NULL DEFAULT 1,
  artifact BOOLEAN NOT NULL DEFAULT FALSE,
  deleted BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(session_id, name)
);
CREATE TABLE IF NOT EXISTS session_file_versions (
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  name TEXT NOT NULL,
  version INT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INT NOT NULL,
  revision INT NOT NULL,
  artifact BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(session_id, name, version)
);
ALTER TABLE session_file_versions ADD COLUMN IF NOT EXISTS object_key TEXT;
CREATE TABLE IF NOT EXISTS workspace_artifacts (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  execution_id TEXT NOT NULL REFERENCES agent_executions(id) ON DELETE CASCADE,
  service_revision_id TEXT REFERENCES agent_service_revisions(id),
  name TEXT NOT NULL,
  file_version INT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  FOREIGN KEY (session_id, name, file_version)
    REFERENCES session_file_versions(session_id, name, version) ON DELETE CASCADE,
  UNIQUE (execution_id, name)
);
CREATE INDEX IF NOT EXISTS workspace_artifacts_session
  ON workspace_artifacts(session_id, created_at DESC, id);
ALTER TABLE workspace_artifacts ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
UPDATE workspace_artifacts SET expires_at=created_at+interval '30 days' WHERE expires_at IS NULL;
ALTER TABLE workspace_artifacts ALTER COLUMN expires_at SET DEFAULT (now()+interval '30 days');
ALTER TABLE workspace_artifacts ALTER COLUMN expires_at SET NOT NULL;
CREATE INDEX IF NOT EXISTS workspace_artifacts_expiry ON workspace_artifacts(expires_at);
ALTER TABLE project_files ADD COLUMN IF NOT EXISTS source_artifact_id TEXT
  REFERENCES workspace_artifacts(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS project_files_source_artifact ON project_files(source_artifact_id)
  WHERE source_artifact_id IS NOT NULL;
CREATE OR REPLACE VIEW active_project_files WITH (security_invoker=true) AS
  SELECT p.* FROM project_files p WHERE p.source_artifact_id IS NULL OR EXISTS (
    SELECT 1 FROM workspace_artifacts a WHERE a.id=p.source_artifact_id AND a.expires_at>now()
  );
CREATE TABLE IF NOT EXISTS model_origins (
  id TEXT PRIMARY KEY,
  origin TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  builtin BOOLEAN NOT NULL DEFAULT FALSE,
  created_by TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS model_connections (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  secret_ref TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT 'anthropic';
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS secret_ciphertext TEXT;
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS model_kind TEXT NOT NULL DEFAULT 'chat';
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS embedding_dimensions INTEGER;
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS last_tested_at TIMESTAMPTZ;
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS last_test_error TEXT;
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS context_window INTEGER;
ALTER TABLE model_connections ADD COLUMN IF NOT EXISTS max_output_tokens INTEGER;
CREATE TABLE IF NOT EXISTS memory_instances (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL,
  engine TEXT NOT NULL CHECK (engine IN ('mem0', 'explicit')),
  model_connection_id TEXT REFERENCES model_connections(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT memory_instances_explicit_model_check CHECK (engine != 'explicit' OR model_connection_id IS NULL),
  UNIQUE (owner_id, name)
);
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT 'ACTIVE';
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS retention_days INTEGER;
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS is_default BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS namespace_strategy TEXT NOT NULL DEFAULT 'service';
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS deployment_id TEXT;
ALTER TABLE memory_instances ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE UNIQUE INDEX IF NOT EXISTS memory_instances_one_deployment
  ON memory_instances(deployment_id) WHERE deployment_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS memory_instances_one_default
  ON memory_instances(owner_id) WHERE is_default AND state!='DELETED';
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS memory_policy
  JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS capability_bindings
  JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS source_type
  TEXT NOT NULL DEFAULT 'harness';
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS runtime_config
  JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS model_connection_id
  TEXT REFERENCES model_connections(id);
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS backup_model_connection_id
  TEXT REFERENCES model_connections(id);
ALTER TABLE agent_service_revisions ADD COLUMN IF NOT EXISTS memory_instance_id
  TEXT REFERENCES memory_instances(id);
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS service_revision_id
  TEXT REFERENCES agent_service_revisions(id);
CREATE TABLE IF NOT EXISTS usage_events (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  application_id TEXT,
  end_user_id TEXT,
  agent_id TEXT,
  session_id TEXT,
  execution_id TEXT,
  kind TEXT NOT NULL,
  quantity INT NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT 'count',
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  event_key TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS event_key TEXT;
CREATE TABLE IF NOT EXISTS audit_events (
  id TEXT PRIMARY KEY,
  owner_id TEXT,
  application_id TEXT,
  end_user_id TEXT,
  actor TEXT,
  action TEXT NOT NULL,
  resource TEXT,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_turns_session ON agent_turns(session_id, seq);
CREATE INDEX IF NOT EXISTS session_files_session ON session_files(session_id);
CREATE INDEX IF NOT EXISTS session_file_versions_file
  ON session_file_versions(session_id, name, version);
-- Migration for databases created before Workspace kept per-file versions.
ALTER TABLE session_files ADD COLUMN IF NOT EXISTS version INT NOT NULL DEFAULT 1;
-- Migration for databases created before debug snapshots were separated from
-- publishable versions.
ALTER TABLE agent_versions ADD COLUMN IF NOT EXISTS debug BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE agent_drafts ADD COLUMN IF NOT EXISTS capabilities JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_versions ADD COLUMN IF NOT EXISTS capabilities JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_drafts ADD COLUMN IF NOT EXISTS image_ref TEXT;
ALTER TABLE agent_drafts ADD COLUMN IF NOT EXISTS image_digest TEXT;
ALTER TABLE agent_versions ADD COLUMN IF NOT EXISTS image_ref TEXT;
ALTER TABLE agent_versions ADD COLUMN IF NOT EXISTS image_digest TEXT;
-- Batch B: optional customer-application/end-user scope. Null keeps the
-- Batch A owner-only path and workspace prefix unchanged.
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS application_id TEXT;
ALTER TABLE agent_sessions ADD COLUMN IF NOT EXISTS end_user_id TEXT;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS application_id TEXT;
ALTER TABLE agent_turns ADD COLUMN IF NOT EXISTS end_user_id TEXT;
ALTER TABLE agent_executions ADD COLUMN IF NOT EXISTS application_id TEXT;
ALTER TABLE agent_executions ADD COLUMN IF NOT EXISTS end_user_id TEXT;
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS application_id TEXT;
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS end_user_id TEXT;
ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS application_id TEXT;
ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS end_user_id TEXT;
CREATE INDEX IF NOT EXISTS agent_sessions_app_user
  ON agent_sessions(application_id, end_user_id, created_at);
CREATE INDEX IF NOT EXISTS application_credentials_app
  ON application_credentials(application_id, state);
CREATE TABLE IF NOT EXISTS end_user_access_tokens (
  token_hash TEXT PRIMARY KEY,
  credential_id TEXT NOT NULL REFERENCES application_credentials(id),
  session_id TEXT NOT NULL REFERENCES agent_sessions(id),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ
);
ALTER TABLE end_user_access_tokens ADD COLUMN IF NOT EXISTS widget_origin TEXT;
CREATE INDEX IF NOT EXISTS end_user_access_tokens_session ON end_user_access_tokens(session_id);
CREATE INDEX IF NOT EXISTS application_deployments_app
  ON application_deployments(application_id);
-- One execution row per ledger job: retries/requeues reuse it instead of
-- accumulating duplicate usage rows.
CREATE UNIQUE INDEX IF NOT EXISTS agent_executions_job ON agent_executions(job_id);
CREATE TABLE IF NOT EXISTS owner_quotas (
  owner_id TEXT NOT NULL,
  key TEXT NOT NULL,
  limit_value BIGINT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, key)
);
CREATE TABLE IF NOT EXISTS tenants (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tenant_members (
  tenant_id TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES platform_users(id),
  role TEXT NOT NULL DEFAULT 'user',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id)
);
CREATE TABLE IF NOT EXISTS tenant_quotas (
  tenant_id TEXT PRIMARY KEY,
  version_limit INT,
  session_limit INT,
  usage_limit BIGINT,
  inflight_limit INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE tenant_quotas ADD COLUMN IF NOT EXISTS inflight_limit INT;
CREATE TABLE IF NOT EXISTS tenant_dispatch_state (
  tenant_id TEXT PRIMARY KEY,
  dispatch_seq BIGINT NOT NULL DEFAULT 0,
  last_dispatched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE SEQUENCE IF NOT EXISTS agentone_tenant_dispatch_seq;
CREATE TABLE IF NOT EXISTS notification_channels (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  url TEXT NOT NULL,
  events TEXT[] NOT NULL DEFAULT '{approval}',
  secret_ciphertext TEXT,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notification_channels_owner
  ON notification_channels(owner_id, state);
"""

MODE_CONFIGURED = 'configured'
MODE_BYO = 'byo'
MAX_FILE_VERSIONS = 100
DEFAULT_QUOTAS = {
    'agents': (20, 1, 500),
    'versions_per_agent': (20, 1, 200),
    'sessions_per_agent': (50, 1, 500),
    'turns_per_session': (100, 1, 10000),
    'files_per_session': (64, 1, 1000),
    'session_bytes': (8388608, 1048576, 1073741824),
    'application_turns_per_minute': (60, 1, 6000),
    'mcp_turns_per_minute': (60, 1, 6000),
    'a2a_turns_per_minute': (60, 1, 6000),
    'agui_turns_per_minute': (60, 1, 6000),
    'project_files': (200, 1, 5000),
    'project_bytes': (536870912, 1048576, 10737418240),
}
NOTIFICATION_EVENTS = ('approval', 'turn_failed')


def _id():
    return str(uuid.uuid4())


def _sha(text):
    return hashlib.sha256((text or '').encode()).hexdigest()



class ProductStore:
    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def _own_agent(con, owner, agent_id):
        rows = con.run(
            """SELECT 1 FROM platform_agents
                WHERE id=:a AND user_id=:o AND deleted_at IS NULL""",
            a=agent_id, o=owner)
        return bool(rows)

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            # CREATE TABLE IF NOT EXISTS is not race-free in PostgreSQL when
            # several api/worker/reconciler pods start together.  Serialize
            # schema bootstrap across processes.
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-product-schema'))")
            from . import loop_budget, limits
            for statement in (SCHEMA + loop_budget.SCHEMA + limits.SCHEMA).strip().split(';\n'):
                if statement.strip():
                    con.run(statement)
            from . import tenancy
            tenancy.ensure_columns(con, tenancy.PRODUCT_TABLES)
            con.run("""CREATE UNIQUE INDEX IF NOT EXISTS usage_events_tenant_event_key
                           ON usage_events(tenant_id,event_key)
                         WHERE event_key IS NOT NULL""")
            # Local vLLM qwen2.5-7b has an 8192-token context window. Seed the
            # connection metadata once when it is still missing so generic
            # context budgeting does not need provider-specific guesses.
            con.run("""UPDATE model_connections
                          SET context_window=COALESCE(context_window,8192),
                              max_output_tokens=COALESCE(max_output_tokens,2048)
                        WHERE model_kind='chat'
                          AND lower(base_url)=lower(:u)
                          AND (context_window IS NULL OR max_output_tokens IS NULL)""",
                    u=config.MODEL_LOCAL_ORIGIN)
            tenancy.enable_rls(con)
            tenancy.ensure_app_role(con)
            tenancy.bootstrap_tenant(con)
            if not con.run("""
                SELECT 1 FROM pg_constraint
                 WHERE conrelid='memory_instances'::regclass
                   AND conname='memory_instances_explicit_model_check'
            """):
                con.run("ALTER TABLE memory_instances DROP CONSTRAINT IF EXISTS memory_instances_check")
                con.run("""
                    ALTER TABLE memory_instances ADD CONSTRAINT memory_instances_explicit_model_check
                      CHECK (engine != 'explicit' OR model_connection_id IS NULL)
                """)
            # Existing deployments predate the revision ledger.  Record one
            # explicit baseline; do not invent historical switches.
            con.run("""
                INSERT INTO agent_service_revisions(
                    tenant_id,id,deployment_id,owner_id,generation,publication_id,version_id,
                    previous_revision_id,action,actor_user_id,reason)
                SELECT d.tenant_id,'rev-base-' || d.id, d.id, d.owner_id, d.generation,
                       d.publication_id, d.active_version_id, NULL,
                       'MIGRATED_BASELINE', NULL, 'schema migration baseline'
                  FROM agent_deployments d
                 WHERE NOT EXISTS (
                       SELECT 1 FROM agent_service_revisions r
                        WHERE r.deployment_id=d.id)
            """)
            # Every Agent Service owns exactly one logical session store.
            # Physical storage remains the shared PostgreSQL pool; the store
            # id is the product isolation and listing boundary.
            con.run("""
                INSERT INTO session_stores(tenant_id,id,owner_id,deployment_id,name)
                SELECT d.tenant_id,'store-' || d.id, d.owner_id, d.id, d.name
                  FROM agent_deployments d
                 WHERE d.state!='DEBUG' AND NOT EXISTS (
                       SELECT 1 FROM session_stores s
                        WHERE s.deployment_id=d.id)
                ON CONFLICT DO NOTHING
            """)
            con.run("""
                UPDATE agent_sessions s
                   SET session_store_id='store-' || s.deployment_id
                 WHERE s.session_store_id IS NULL
                   AND EXISTS (SELECT 1 FROM session_stores st
                                WHERE st.deployment_id=s.deployment_id)
            """)
            # v73.9 backfill: release stale Memory bindings and close idle sessions
            # left on OFFLINE/DELETED services.
            if con.run("SELECT to_regclass('public.memory_instances')")[0][0]:
                con.run("""
                    UPDATE memory_instances m SET deployment_id=NULL,updated_at=now()
                     WHERE m.deployment_id IS NOT NULL AND NOT EXISTS (
                       SELECT 1 FROM agent_deployments d
                        WHERE d.id=m.deployment_id AND d.state IN ('ACTIVE','DEBUG'))
                """)
            for stale in con.run("""
                SELECT s.id FROM agent_sessions s
                 WHERE s.state='ACTIVE' AND NOT EXISTS (
                   SELECT 1 FROM agent_deployments d
                    WHERE d.id=s.deployment_id AND d.owner_id=s.owner_id
                      AND d.state IN ('ACTIVE','DEBUG'))
                   AND NOT EXISTS (
                     SELECT 1 FROM agent_turns t
                      WHERE t.session_id=s.id AND t.state IN ('QUEUED','RUNNING','RECOVERING'))
            """):
                con.run("""UPDATE agent_sessions SET state='CLOSED',closed_at=now()
                            WHERE id=:s AND state='ACTIVE'""", s=stale[0])

    # ------------------------------------------------------------- drafts
    def get_draft(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,mode,system_prompt,source,source_sha256,
                          dependency_profile,runtime_kind,model_connection_id,
                          capabilities,image_ref,image_digest,updated_at
                     FROM agent_drafts WHERE agent_id=:a AND owner_id=:o""",
                a=agent_id, o=owner)
            return self._draft_row(rows[0]) if rows else None

    @staticmethod
    def _draft_row(row):
        return {'id': row[0], 'agent_id': row[1], 'owner_id': row[2],
                'mode': row[3], 'system_prompt': row[4], 'source': row[5],
                'source_sha256': row[6], 'dependency_profile': row[7],
                'runtime_kind': row[8], 'model_connection_id': row[9],
                'capabilities': row[10], 'image_ref': row[11],
                'image_digest': row[12], 'updated_at': row[13]}

    def save_draft(self, owner, agent_id, mode, runtime_kind, system_prompt='',
                   source='', dependency_profile='stdlib-v1',
                   model_connection_id=None, capabilities=None,
                   image_ref=None, image_digest=None):
        if mode not in (MODE_CONFIGURED, MODE_BYO, 'byo_image'):
            raise ProductError('invalid mode')
        if runtime_kind not in ('container', 'cube', 'vm'):
            raise ProductError('runtime_kind=container|cube|vm required')
        if mode == MODE_CONFIGURED:
            source = ''
            if not (system_prompt or '').strip():
                raise ProductError('configured agent requires instructions')
        elif mode == 'byo_image':
            source = ''
            if runtime_kind != 'container':
                raise ProductError('BYO image currently supports container only')
            if not image_ref or not image_digest:
                raise ProductError('BYO image requires image_ref and image_digest')
        else:
            if not (source or '').strip():
                raise ProductError('BYO agent requires source')
            source_limit = self._limit_value('byo_source_max_bytes')
            if len(source.encode()) > source_limit:
                raise ProductError('source exceeds %d bytes' % source_limit)
        digest = _sha(source) if mode == MODE_BYO else None
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            validate_bindings(con, owner, capabilities)
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            rows = con.run(
                """INSERT INTO agent_drafts(tenant_id,id,agent_id,owner_id,mode,system_prompt,source,
                       source_sha256,dependency_profile,runtime_kind,model_connection_id,
                       capabilities,image_ref,image_digest,updated_at)
                   VALUES(current_setting('app.tenant_id'),:i,:a,:o,:m,:s,:src,:h,:d,:r,:mc,(:cap)::jsonb,
                          :img,:dig,now())
                   ON CONFLICT(agent_id) DO UPDATE SET mode=excluded.mode,
                     system_prompt=excluded.system_prompt, source=excluded.source,
                     source_sha256=excluded.source_sha256,
                     dependency_profile=excluded.dependency_profile,
                     runtime_kind=excluded.runtime_kind,
                     model_connection_id=excluded.model_connection_id,
                     capabilities=excluded.capabilities,
                     image_ref=excluded.image_ref,
                     image_digest=excluded.image_digest, updated_at=now()
                   RETURNING id""",
                i=_id(), a=agent_id, o=owner, m=mode, s=system_prompt,
                src=source, h=digest, d=dependency_profile, r=runtime_kind,
                mc=model_connection_id, cap=json.dumps(capabilities or {}),
                img=image_ref, dig=image_digest)
            return rows[0][0]

    # ------------------------------------------------------------- versions
    def create_version(self, owner, agent_id, mode, runtime_kind, system_prompt,
                       source='', dependency_profile='stdlib-v1',
                       model_connection_id=None, debug=False, capabilities=None,
                       image_ref=None, image_digest=None):
        if mode not in (MODE_CONFIGURED, MODE_BYO, 'byo_image'):
            raise ProductError('invalid mode')
        if runtime_kind not in ('container', 'cube', 'vm'):
            raise ProductError('runtime_kind=container|cube|vm required')
        if mode == MODE_CONFIGURED:
            if not (system_prompt or '').strip():
                raise ProductError('configured agent requires instructions')
            source = ''
        elif mode == 'byo_image':
            source = ''
            if runtime_kind != 'container':
                raise ProductError('BYO image currently supports container only')
            if not image_ref or not image_digest:
                raise ProductError('BYO image requires image_ref and image_digest')
        else:
            if not (source or '').strip():
                raise ProductError('BYO agent requires source')
            source_limit = self._limit_value('byo_source_max_bytes')
            if len(source.encode()) > source_limit:
                raise ProductError('source exceeds %d bytes' % source_limit)
        if not debug and not self.check_quota(owner, 'versions_per_agent',
                                              agent_id=agent_id):
            raise ProductError('version quota exceeded')
        if not debug:
            self.check_tenant_quota(
                connection=None, check_version=True, increment=1,
                owner=owner, agent_id=agent_id)
        digest = _sha(source) if mode == MODE_BYO else None
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'agents', agent_id)
            validate_bindings(con, owner, capabilities)
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            con.run("SELECT pg_advisory_xact_lock(hashtext(:a))", a=agent_id)
            rows = con.run("SELECT COALESCE(MAX(seq),0)+1 FROM agent_versions WHERE agent_id=:a", a=agent_id)
            seq = rows[0][0]
            vid = _id()
            con.run(
                """INSERT INTO agent_versions(tenant_id,id,agent_id,owner_id,seq,mode,system_prompt,
                       source,source_sha256,dependency_profile,runtime_kind,
                       model_connection_id,capabilities,image_ref,image_digest,
                       debug)
                   VALUES(current_setting('app.tenant_id'),:i,:a,:o,:seq,:m,:s,:src,:h,:d,:r,:mc,
                          (:cap)::jsonb,:img,:dig,:dbg)""",
                i=vid, a=agent_id, o=owner, seq=seq, m=mode, s=system_prompt,
                src=source, h=digest, d=dependency_profile, r=runtime_kind,
                mc=model_connection_id, cap=json.dumps(capabilities or {}),
                img=image_ref, dig=image_digest, dbg=bool(debug))
            return {'id': vid, 'seq': seq, 'source_sha256': digest}

    def list_versions(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,mode,system_prompt,source,source_sha256,dependency_profile,
                          runtime_kind,model_connection_id,capabilities,
                          image_ref,image_digest,debug,created_at
                     FROM agent_versions WHERE agent_id=:a AND owner_id=:o ORDER BY seq""",
                a=agent_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'mode': r[2], 'system_prompt': r[3],
                     'source': r[4], 'source_sha256': r[5], 'dependency_profile': r[6],
                     'runtime_kind': r[7], 'model_connection_id': r[8],
                     'capabilities': r[9], 'image_ref': r[10],
                     'image_digest': r[11], 'debug': r[12],
                     'created_at': r[13]} for r in rows]

    def get_version(self, owner, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,seq,mode,system_prompt,source,source_sha256,
                          dependency_profile,runtime_kind,model_connection_id,
                          capabilities,image_ref,image_digest,debug
                     FROM agent_versions WHERE id=:i AND owner_id=:o""",
                i=version_id, o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2], 'seq': r[3],
                    'mode': r[4], 'system_prompt': r[5], 'source': r[6],
                    'source_sha256': r[7], 'dependency_profile': r[8],
                    'runtime_kind': r[9], 'model_connection_id': r[10],
                    'capabilities': r[11], 'image_ref': r[12],
                    'image_digest': r[13], 'debug': r[14]}

    # ---------------------------------------------------------- publications
    def publish(self, owner, agent_id, version_id):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'agents', agent_id)
            if not self._own_agent(con, owner, agent_id):
                raise ProductError('agent not found')
            rows = con.run(
                """SELECT 1 FROM agent_versions
                    WHERE id=:v AND agent_id=:a AND owner_id=:o AND debug=FALSE""",
                v=version_id, a=agent_id, o=owner)
            if not rows:
                raise ProductError('version not found')
            # Publications are immutable service revisions.  Earlier ones stay
            # ONLINE so a deployment can switch back (rollback) without
            # republishing; sessions remain pinned to their own version.
            # Idempotency scope: owner + agent + version.  Serialize concurrent
            # requests for the same version without deleting historical rows.
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k="publication:%s:%s" % (agent_id, version_id))
            existing = con.run(
                """SELECT id,state FROM agent_publications
                    WHERE agent_id=:a AND owner_id=:o AND version_id=:v
                      AND state IN ('ONLINE','OFFLINE') ORDER BY created_at LIMIT 1""",
                a=agent_id, o=owner, v=version_id)
            if existing:
                if existing[0][1] != 'ONLINE':
                    raise ProductError('该版本已下线，请使用恢复操作')
                return {'id': existing[0][0], 'version_id': version_id,
                        'idempotent': True}
            pid = _id()
            con.run("""INSERT INTO agent_publications(tenant_id,id,agent_id,owner_id,version_id,state)
                       VALUES(current_setting('app.tenant_id'),:i,:a,:o,:v,'ONLINE')""",
                    i=pid, a=agent_id, o=owner, v=version_id)
            return {'id': pid, 'version_id': version_id, 'idempotent': False}

    def list_publications(self, owner, agent_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT p.id,p.version_id,p.state,p.created_at,v.seq
                     FROM agent_publications p JOIN agent_versions v ON v.id=p.version_id
                    WHERE p.agent_id=:a AND p.owner_id=:o ORDER BY p.created_at""",
                a=agent_id, o=owner)
            return [{'id': r[0], 'version_id': r[1], 'state': r[2],
                     'created_at': r[3], 'version_seq': r[4]} for r in rows]

    # --------------------------------------------------------------- debug
    def debug_session(self, owner, agent_id):
        draft = self.get_draft(owner, agent_id)
        if not draft:
            raise ProductError('save a draft first')
        if not self.check_quota(owner, 'sessions_per_agent', agent_id=agent_id):
            raise ProductError('session quota exceeded')
        version = self.create_version(
            owner, agent_id, draft['mode'], draft['runtime_kind'],
            draft['system_prompt'], draft['source'], draft['dependency_profile'],
            draft['model_connection_id'], debug=True,
            capabilities=draft.get('capabilities') or {},
            image_ref=draft.get('image_ref'),
            image_digest=draft.get('image_digest'))
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'agents', agent_id)
            pid = _id()
            con.run("""INSERT INTO agent_publications(tenant_id,id,agent_id,owner_id,version_id,state)
                       VALUES(current_setting('app.tenant_id'),:i,:a,:o,:v,'DEBUG')""",
                    i=pid, a=agent_id, o=owner, v=version['id'])
            did = _id()
            token = secrets.token_urlsafe(24)
            con.run("""INSERT INTO agent_deployments(tenant_id,id,agent_id,owner_id,name,publication_id,
                       active_version_id,state,endpoint_token_hash)
                       VALUES(current_setting('app.tenant_id'),:i,:a,:o,'debug',:p,:v,'DEBUG',:h)""",
                    i=did, a=agent_id, o=owner, p=pid, v=version['id'], h=_sha(token))
            rid = _id()
            self._require_model_connection(con, owner, draft['model_connection_id'])
            con.run("""INSERT INTO agent_service_revisions(
                       tenant_id,id,deployment_id,owner_id,generation,publication_id,version_id,
                       action,actor_user_id,model_connection_id)
                       VALUES(current_setting('app.tenant_id'),:i,:d,:o,1,:p,:v,'DEBUG',:o,:m)""",
                    i=rid,d=did,o=owner,p=pid,v=version['id'],m=draft['model_connection_id'])
            sid = _id()
            con.run("""INSERT INTO agent_sessions(tenant_id,id,agent_id,owner_id,deployment_id,version_id,title,service_revision_id)
                       VALUES(current_setting('app.tenant_id'),:i,:a,:o,:d,:v,'调试会话',:r)""",
                    i=sid, a=agent_id, o=owner, d=did, v=version['id'],r=rid)
            return {'session_id': sid, 'deployment_id': did,
                    'version_id': version['id'], 'seq': version['seq']}

    # ---------------------------------------------------------- deployments
    @staticmethod
    def _require_vpc(con, owner, vpc_id):
        if not vpc_id or not con.run("SELECT to_regclass('vpcs')")[0][0]:
            raise ProductError('VPC not available')
        rows = con.run(
            """SELECT 1 FROM vpcs WHERE id=:i AND tenant=:o AND state='ACTIVE'""",
            i=vpc_id, o=owner)
        if not rows:
            raise ProductError('VPC not found or not active')

    @staticmethod
    def _require_model_connection(con, owner, connection_id):
        if connection_id is not None and (
            not isinstance(connection_id, str) or not connection_id or not con.run(
                """SELECT 1 FROM model_connections WHERE id=:i AND owner_id=:o
                   AND state='ACTIVE' AND model_kind='chat' FOR SHARE""", i=connection_id, o=owner)
        ):
            raise ProductError('active model connection not found')

    @staticmethod
    def _memory_policy(policy):
        policy = dict(policy or {})
        namespace = 'service'
        retention = policy.get('retention_days')
        if retention is not None:
            try:
                retention = int(retention)
            except (TypeError, ValueError):
                raise ProductError('retention_days must be an integer') from None
            if retention < 0 or retention > 3650:
                raise ProductError('retention_days must be 0..3650')
        extraction = str(policy.get('extraction') or 'candidate')
        if extraction not in ('candidate', 'auto', 'off'):
            raise ProductError('memory extraction must be candidate, auto or off')
        return {'namespace': namespace, 'retention_days': retention,
                'long_term': bool(policy.get('long_term', True)),
                'session': bool(policy.get('session', True)),
                'extraction': extraction}

    SERVICE_BINDING_KEYS = ('mcp_external', 'tool_version_ids', 'tools',
                            'knowledge_base_ids', 'knowledge_version_ids',
                            'skill_version_ids')

    def _limit_value(self, key):
        from . import limits
        return limits.get(self.ledger, key)

    def _runtime_config(self, value):
        value = dict(value or {})
        raw_protocols = value.get('protocols')
        if raw_protocols is None:
            raw_protocols = [value.get('protocol') or 'http']
        if not isinstance(raw_protocols, list) or not raw_protocols:
            raise ProductError('protocols must be a non-empty list')
        protocols = []
        for item in raw_protocols:
            protocol = str(item or '')
            if protocol not in ('http', 'mcp', 'a2a', 'agui'):
                raise ProductError('protocol must be http, mcp, a2a or agui')
            if protocol not in protocols:
                protocols.append(protocol)
        if not protocols:
            raise ProductError('at least one protocol is required')
        session_affinity = bool(value.get('session_affinity'))
        primary = str(value.get('primary_protocol') or protocols[0])
        if primary not in protocols:
            raise ProductError('primary_protocol must be one of protocols')
        runtime_kind = str(value.get('runtime_kind') or 'container')
        if runtime_kind not in ('container', 'cube', 'vm'):
            raise ProductError('runtime_kind must be container, cube or vm')
        network = str(value.get('network_mode') or 'public')
        if network not in ('public', 'vpc', 'both'):
            raise ProductError('network_mode must be public, vpc or both')
        lifecycle = value.get('lifecycle') or {}
        if not isinstance(lifecycle, dict):
            raise ProductError('lifecycle must be an object')
        idle = lifecycle.get('idle_seconds')
        maximum = lifecycle.get('max_seconds')
        for name, item in (('idle_seconds', idle), ('max_seconds', maximum)):
            if item is not None:
                try:
                    item = int(item)
                except (TypeError, ValueError):
                    raise ProductError(name + ' must be an integer') from None
                if item < 60 or item > 86400 * 7:
                    raise ProductError(name + ' must be 60..604800')
        resources = value.get('resources') or {}
        if not isinstance(resources, dict):
            raise ProductError('resources must be an object')
        clean_resources = {}
        for key in ('cpu', 'memory'):
            if not resources.get(key):
                continue
            item = str(resources[key])
            pattern = r'^(\d+(?:\.\d+)?|\d+m)$' if key == 'cpu' else r'^\d+(?:Mi|Gi)$'
            if not re.match(pattern, item):
                raise ProductError('invalid %s resource value' % key)
            clean_resources[key] = item
        environment = value.get('environment') or {}
        env_limit = self._limit_value('runtime_environment_max_keys')
        if not isinstance(environment, dict) or len(environment) > env_limit:
            raise ProductError('environment must be an object (<=%d keys)' % env_limit)
        network_config = value.get('network_config') or {}
        if not isinstance(network_config, dict):
            raise ProductError('network_config must be an object')
        if network in ('vpc', 'both') and not network_config.get('vpc_id'):
            raise ProductError('vpc network requires vpc_id')
        image_ref = str(value.get('image_ref') or '')
        image_digest = str(value.get('image_digest') or '')
        pool = value.get('pool') or {}
        if not isinstance(pool, dict):
            raise ProductError('pool must be an object')
        pool_profile = pool.get('profile')
        if pool_profile is None:
            pool_profile = 'default'
        else:
            pool_profile = str(pool_profile)
            if not re.match(r'^[a-z0-9][a-z0-9._-]{0,63}$', pool_profile):
                raise ProductError(
                    'pool.profile must match ^[a-z0-9][a-z0-9._-]{0,63}$')
        return {
            'protocol': primary, 'protocols': protocols,
            'primary_protocol': primary,
            'session_affinity': session_affinity,
            'network_mode': network,
            'runtime_kind': runtime_kind,
            'network_config': network_config,
            'lifecycle': {'idle_seconds': idle, 'max_seconds': maximum},
            'resources': clean_resources,
            'environment': {str(k): str(v) for k, v in environment.items()},
            'pool': {'profile': pool_profile},
            'image_ref': image_ref, 'image_digest': image_digest}

    def publication_version_id(self, owner, publication_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT version_id FROM agent_publications
                    WHERE id=:p AND owner_id=:o AND state='ONLINE'""",
                p=publication_id, o=owner)
        if not rows:
            raise ProductError('online publication not found')
        return rows[0][0]

    def normalize_capability_bindings(self, owner, version_id, overrides):
        """Validate service-level concrete bindings against the version."""
        if not overrides:
            return {}
        if not isinstance(overrides, dict):
            raise ProductError('capability_bindings must be an object')
        unknown = set(overrides) - set(self.SERVICE_BINDING_KEYS)
        if unknown:
            raise ProductError('unsupported capability binding: ' +
                               ', '.join(sorted(unknown)))
        from .capabilities import CapabilityError, CapabilityStore
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT capabilities FROM agent_versions
                    WHERE id=:v AND owner_id=:o""", v=version_id, o=owner)
        version_caps = (rows[0][0] if rows else {}) or {}
        slots = version_caps.get('slot_policy') or {}
        caps = CapabilityStore(self.ledger)
        stored = {}
        try:
            if 'mcp_external' in overrides:
                stored['mcp_external'] = caps.normalize(
                    owner, {'mcp_external': overrides['mcp_external']})['mcp_external']
            if 'knowledge_base_ids' in overrides:
                if 'knowledge_version_ids' in overrides:
                    raise CapabilityError('请选择知识库，不要同时提交文档版本')
                bases = caps.validate_knowledge_bases(
                    owner, overrides['knowledge_base_ids'])
                versions = caps.expand_knowledge_bases(owner, bases)
                normalized = caps.normalize(
                    owner, {'knowledge_version_ids': versions})
                stored['knowledge_base_ids'] = bases
                stored['knowledge_version_ids'] = normalized['knowledge_version_ids']
            elif 'knowledge_version_ids' in overrides:
                stored['knowledge_version_ids'] = caps.normalize(
                    owner, {'knowledge_version_ids':
                            overrides['knowledge_version_ids']})['knowledge_version_ids']
            if 'skill_version_ids' in overrides:
                stored['skill_version_ids'] = caps.normalize(
                    owner, {'skill_version_ids':
                            overrides['skill_version_ids']})['skill_version_ids']
            if 'tool_version_ids' in overrides or 'tools' in overrides:
                normalized = caps.normalize(owner, {
                    'tool_version_ids': overrides.get('tool_version_ids') or [],
                    'tools': overrides.get('tools') or {}})
                stored['tool_version_ids'] = normalized['tool_version_ids']
                stored['tools'] = normalized['tools']
        except CapabilityError as exc:
            raise ProductError(str(exc)) from None
        limits = {'sandbox_max': ('tool_version_ids', 'sandbox_max', 4),
                  'mcp_max': ('mcp_external', 'mcp_max', 3),
                  'knowledge_max': ('knowledge_base_ids', 'knowledge_max', 10),
                  'skill_max': ('skill_version_ids', 'skill_max', 20)}
        if slots:
            for slot_key, (binding_key, limit_key, default) in limits.items():
                if slot_key == 'knowledge_max' and 'knowledge_base_ids' not in stored:
                    binding_key = 'knowledge_version_ids'
                if binding_key in stored:
                    maximum = int(slots.get(limit_key, default))
                    if len(stored[binding_key] or []) > maximum:
                        raise ProductError(
                            '%s exceeds version slot limit %s' %
                            (binding_key, maximum))
        return {key: stored[key] for key in self.SERVICE_BINDING_KEYS
                if key in stored}

    def _version_binding_snapshot(self, con, owner, version_id):
        rows = con.run(
            """SELECT capabilities FROM agent_versions
                WHERE id=:v AND owner_id=:o""", v=version_id, o=owner)
        caps = (rows[0][0] if rows else {}) or {}
        return {key: caps[key] for key in self.SERVICE_BINDING_KEYS
                if caps.get(key) is not None}

    def apply_service_bindings(self, version, session):
        result = dict(version)
        caps = dict(result.get('capabilities') or {})
        bindings = (session or {}).get('capability_bindings') or {}
        for key in self.SERVICE_BINDING_KEYS:
            if key in bindings:
                caps[key] = bindings[key]
        result['capabilities'] = caps
        runtime = (session or {}).get('runtime_config') or {}
        if runtime.get('runtime_kind'):
            result['runtime_kind'] = runtime['runtime_kind']
        return result

    def create_memory_instance(self, owner, name, engine, model_connection_id=None,
                               description='', retention_days=None,
                               is_default=False):
        name = str(name or '').strip()
        if not name or len(name.encode()) > 120 or name.startswith('__deleted_component__:'):
            raise ProductError('memory instance name required (<=120 bytes)')
        if engine not in ('mem0', 'explicit'):
            raise ProductError('memory engine must be mem0 or explicit')
        if (engine == 'mem0') != (model_connection_id is not None):
            raise ProductError('Mem0 requires a model connection; explicit memory has no model')
        if retention_days is not None:
            try:
                retention_days = int(retention_days)
            except (TypeError, ValueError):
                raise ProductError('retention_days must be an integer') from None
            if retention_days < 0 or retention_days > 3650:
                raise ProductError('retention_days must be 0..3650')
        instance_id = _id()
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            self._require_model_connection(con, owner, model_connection_id)
            if is_default:
                con.run("""UPDATE memory_instances SET is_default=FALSE,updated_at=now()
                           WHERE owner_id=:o AND is_default""", o=owner)
            rows = con.run(
                """INSERT INTO memory_instances(tenant_id,id,owner_id,name,engine,model_connection_id,
                       description,retention_days,is_default)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:n,:e,:m,:d,:r,:default_flag)
                   ON CONFLICT (owner_id,name) DO NOTHING
                   RETURNING created_at""",
                i=instance_id, o=owner, n=name, e=engine, m=model_connection_id,
                d=str(description or '')[:500], r=retention_days,
                default_flag=bool(is_default))
            if not rows:
                raise ProductError('memory instance name already in use')
        return {'id': instance_id, 'name': name, 'engine': engine,
                'model_connection_id': model_connection_id,
                'description': str(description or '')[:500],
                'retention_days': retention_days, 'is_default': bool(is_default),
                'created_at': rows[0][0]}

    def set_default_memory_instance(self, owner, instance_id, is_default=True):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT 1 FROM memory_instances
                   WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
                i=instance_id, o=owner)
            if not rows:
                raise ProductError('memory instance not found')
            if is_default:
                con.run("""UPDATE memory_instances SET is_default=FALSE,updated_at=now()
                           WHERE owner_id=:o AND is_default AND id!=:i""",
                        o=owner, i=instance_id)
            con.run("""UPDATE memory_instances SET is_default=:d,updated_at=now()
                       WHERE id=:i AND owner_id=:o""",
                    d=bool(is_default), i=instance_id, o=owner)
        return {'id': instance_id, 'is_default': bool(is_default)}

    def bind_memory_model(self, owner, instance_id, model_connection_id):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            self._require_model_connection(con, owner, model_connection_id)
            rows = con.run(
                """UPDATE memory_instances SET model_connection_id=:m
                   WHERE id=:i AND owner_id=:o AND engine='mem0' RETURNING id""",
                i=instance_id, o=owner, m=model_connection_id)
            if not rows:
                raise ProductError('Mem0 instance not found')
        return {'id': instance_id, 'model_connection_id': model_connection_id}

    def list_memory_instances(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT m.id,m.name,m.engine,m.model_connection_id,m.created_at,m.state,
                          m.description,m.retention_days,m.is_default,m.namespace_strategy,
                          (SELECT count(DISTINCT d.id) FROM agent_service_revisions r
                             JOIN agent_deployments d ON d.id=r.deployment_id
                            WHERE r.owner_id=m.owner_id AND r.memory_instance_id=m.id
                              AND d.state='ACTIVE' AND r.generation=d.generation),
                          (SELECT count(*) FROM memory_facts f
                            WHERE f.owner_id=m.owner_id AND f.memory_instance_id=m.id
                              AND f.state='ACTIVE'),
                          m.deployment_id,
                          (SELECT d.name FROM agent_deployments d
                            WHERE d.id=m.deployment_id)
                   FROM memory_instances m WHERE m.owner_id=:o AND m.state!='DELETED'
                  ORDER BY m.is_default DESC,m.created_at DESC,m.id""", o=owner)
        return [{'id': row[0], 'name': row[1], 'engine': row[2],
                 'model_connection_id': row[3], 'created_at': row[4],
                 'state': row[5], 'description': row[6],
                 'retention_days': row[7], 'is_default': row[8],
                 'namespace_strategy': row[9], 'bound_services': row[10],
                 'active_facts': row[11], 'deployment_id': row[12],
                 'deployment_name': row[13]} for row in rows]

    def get_memory_instance(self, owner, instance_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,engine,model_connection_id,created_at,state,
                          description,retention_days,is_default,namespace_strategy
                   FROM memory_instances
                  WHERE id=:i AND owner_id=:o AND state!='DELETED'""",
                i=instance_id, o=owner)
            if not rows:
                raise ProductError('memory instance not found')
            r = rows[0]
            counts = con.run(
                """SELECT
                     count(*) FILTER (WHERE state='ACTIVE'),
                     count(*) FILTER (WHERE state='CANDIDATE'),
                     count(DISTINCT end_user_id) FILTER (WHERE end_user_id IS NOT NULL),
                     max(updated_at)
                   FROM memory_facts WHERE owner_id=:o AND memory_instance_id=:i""",
                o=owner, i=instance_id)[0]
            items = con.run(
                """SELECT count(*) FROM memory_items
                   WHERE owner_id=:o AND memory_instance_id=:i AND state='ACTIVE'""",
                o=owner, i=instance_id)[0][0]
            rows = con.run(
                """SELECT d.id,d.name,d.service_mode,r.generation,r.memory_policy
                     FROM agent_deployments d
                     JOIN agent_service_revisions r
                       ON r.deployment_id=d.id AND r.generation=d.generation
                    WHERE d.identity_id IS NOT NULL AND d.owner_id=:o
                      AND r.memory_instance_id=:i AND d.state='ACTIVE'""",
                o=owner, i=instance_id)
            bindings = rows
            end_users = con.run(
                """SELECT end_user_id,count(*) FILTER (WHERE state='ACTIVE'),
                          max(updated_at)
                     FROM memory_facts
                    WHERE owner_id=:o AND memory_instance_id=:i
                      AND end_user_id IS NOT NULL AND state!='DELETED'
                    GROUP BY end_user_id ORDER BY 2 DESC,end_user_id LIMIT 100""",
                o=owner, i=instance_id)
        return {'id': r[0], 'name': r[1], 'engine': r[2],
                'model_connection_id': r[3], 'created_at': r[4],
                'state': r[5], 'description': r[6], 'retention_days': r[7],
                'is_default': r[8], 'namespace_strategy': r[9],
                'facts_active': counts[0], 'facts_candidate': counts[1],
                'end_users': counts[2], 'last_fact_at': counts[3],
                'items_active': items,
                'end_user_list': [{'end_user_id': u[0], 'facts': u[1],
                                   'last_fact_at': u[2]} for u in end_users],
                'bindings': [{'deployment_id': b[0], 'deployment_name': b[1],
                              'service_mode': b[2], 'generation': b[3],
                              'memory_policy': b[4] or {}} for b in bindings]}

    @staticmethod
    def _require_memory_instance(con, owner, instance_id):
        if instance_id is None:
            return
        if not isinstance(instance_id, str) or not instance_id:
            raise ProductError('memory instance not found')
        rows=con.run("SELECT engine,model_connection_id FROM memory_instances WHERE id=:i AND owner_id=:o AND state='ACTIVE'",
                     i=instance_id,o=owner)
        if not rows:
            raise ProductError('memory instance not found')
        if rows[0][0]=='mem0':
            if not rows[0][1]:
                raise ProductError('Mem0 model connection missing')
            ProductStore._require_model_connection(con,owner,rows[0][1])

    @staticmethod
    def _validate_release_dependencies(con, owner, version_id):
        rows = con.run("SELECT capabilities,mode,image_ref,image_digest,runtime_kind FROM agent_versions WHERE id=:v AND owner_id=:o",
                       v=version_id, o=owner)
        if not rows:
            raise ProductError('version not found')
        caps = rows[0][0] or {}
        if rows[0][1] == 'byo_image':
            ref,digest,kind=rows[0][2:]
            repository=str(ref or '').split('@',1)[0]
            if repository not in config.BYO_IMAGE_ALLOW:
                approved = con.run('''SELECT 1 FROM image_versions v JOIN image_repositories r ON r.id=v.repository_id
                                      WHERE v.digest=:d AND v.owner_id=:o AND r.owner_id=:o AND r.state='ACTIVE'
                                        AND v.scan_state='PASSED' AND v.approval_state='APPROVED'
                                        AND v.runtime_kind=:k AND :ref=:host || '/' || r.namespace || '@' || v.digest''',
                                   d=digest,o=owner,k=kind,ref=ref,host=config.REGISTRY_HOST.rstrip('/')) if config.IMAGE_CATALOG_DEPLOY else []
                if not approved:
                    raise ProductError('image dependency unavailable or unauthorized')
        validate_bindings(con, owner, caps)
        for vid in caps.get('tool_version_ids') or []:
            if not con.run("""SELECT 1 FROM tool_versions v JOIN tools t ON t.id=v.tool_id
                           WHERE v.id=:i AND v.state='ACTIVE' AND t.state='ACTIVE'
                             AND (t.owner_id=:o OR t.scope='builtin')""", i=vid, o=owner):
                raise ProductError('tool dependency unavailable or unauthorized')
        for binding in caps.get('mcp_external') or []:
            server = con.run("SELECT tools,catalog_sha256,name FROM mcp_servers WHERE id=:i AND owner_id=:o AND state='ACTIVE'",
                             i=binding.get('server_id'), o=owner)
            if not server or not set(binding.get('tools') or []).issubset(
                    {item.get('name') for item in server[0][0] or []}):
                raise ProductError('MCP dependency unavailable or unauthorized')
            from . import mcp_projection
            try:
                mcp_projection.validate(con,owner,{'id':binding.get('server_id'),'catalog_sha256':server[0][1],'name':server[0][2]},binding)
            except ValueError as exc:
                raise ProductError(str(exc)) from None

    def deploy(self, owner, agent_id, publication_id, name, model_connection_id=None,
               memory_instance_id=None, service_mode='service', memory_policy=None,
               capability_bindings=None, source_type='harness', runtime_config=None,
               backup_model_connection_id=None):
        mode = str(service_mode or 'service')
        if mode not in ('service', 'session', 'worker'):
            raise ProductError('service_mode=service|session|worker required')
        memory_scope = {'service': 'session', 'session': 'project',
                        'worker': 'end_user'}[mode]
        policy = self._memory_policy(memory_policy) if memory_instance_id else {}
        if source_type not in ('harness', 'custom'):
            raise ProductError('source_type must be harness or custom')
        runtime = self._runtime_config(runtime_config)
        if source_type == 'custom' and not runtime.get('image_ref'):
            raise ProductError('custom runtime requires image_ref')
        if source_type == 'custom' and runtime.get('runtime_kind') != 'container':
            raise ProductError('custom runtime currently supports container only')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'agents', agent_id)
            rows = con.run(
                """SELECT version_id FROM agent_publications
                    WHERE id=:p AND agent_id=:a AND owner_id=:o AND state='ONLINE'""",
                p=publication_id, a=agent_id, o=owner)
            if not rows:
                raise ProductError('online publication not found')
            self._require_model_connection(con, owner, model_connection_id)
            self._require_model_connection(con, owner, backup_model_connection_id)
            if (backup_model_connection_id and
                    backup_model_connection_id == model_connection_id):
                raise ProductError('backup model must differ from primary')
            self._require_memory_instance(con, owner, memory_instance_id)
            if runtime.get('network_mode') in ('vpc', 'both'):
                self._require_vpc(con, owner, runtime['network_config']['vpc_id'])
            if capability_bindings is None:
                capability_bindings = self._version_binding_snapshot(
                    con, owner, rows[0][0])
            self._validate_release_dependencies(con, owner, rows[0][0])
            token = secrets.token_urlsafe(24)
            did = _id()
            identity_id = 'idv-' + did
            scopes = {'model': bool(model_connection_id),
                      'memory': bool(memory_instance_id),
                      'mcp': len((capability_bindings or {}).get('mcp_external') or []),
                      'sandbox': len((capability_bindings or {}).get('tool_version_ids') or []),
                      'knowledge': len((capability_bindings or {}).get('knowledge_version_ids') or []),
                      'skills': len((capability_bindings or {}).get('skill_version_ids') or [])}
            con.run(
                """INSERT INTO agent_deployments(tenant_id,id,agent_id,owner_id,name,publication_id,
                       active_version_id,endpoint_token_hash,service_mode,memory_scope,identity_id)
                   VALUES(current_setting('app.tenant_id'),:i,:a,:o,:n,:p,:v,:h,:mode,:scope,:idv)""",
                i=did, a=agent_id, o=owner, n=name, p=publication_id,
                v=rows[0][0], h=_sha(token), mode=mode, scope=memory_scope,
                idv=identity_id)
            con.run(
                """INSERT INTO agent_identities(id,owner_id,deployment_id,name,scopes)
                   VALUES(:i,:o,:d,:n,CAST(:s AS jsonb))""",
                i=identity_id, o=owner, d=did, n=name,
                s=json.dumps(scopes))
            store_id = 'store-' + did
            con.run(
                """INSERT INTO session_stores(tenant_id,id,owner_id,deployment_id,name)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:d,:n)""",
                i=store_id, o=owner, d=did, n=name)
            if memory_instance_id:
                bound = con.run(
                    """SELECT deployment_id FROM memory_instances
                        WHERE id=:i AND owner_id=:o FOR UPDATE""",
                    i=memory_instance_id, o=owner)
                if not bound:
                    raise ProductError('memory instance not found')
                if bound[0][0] and bound[0][0] != did:
                    raise ProductError(
                        'memory instance is already bound to another service')
                con.run(
                    """UPDATE memory_instances SET deployment_id=:d,updated_at=now()
                        WHERE id=:i""", d=did, i=memory_instance_id)
            rid = _id()
            con.run(
                """INSERT INTO agent_service_revisions(
                       tenant_id,id,deployment_id,owner_id,generation,publication_id,version_id,
                       previous_revision_id,action,actor_user_id,reason,model_connection_id,memory_instance_id,memory_policy,capability_bindings,source_type,runtime_config,backup_model_connection_id)
                   VALUES(current_setting('app.tenant_id'),:i,:d,:o,1,:p,:v,NULL,'CREATE',:a,'' ,:mc,:mi,CAST(:pol AS jsonb),CAST(:cb AS jsonb),:st,CAST(:rc AS jsonb),:bmc)""",
                i=rid, d=did, o=owner, p=publication_id, v=rows[0][0], a=owner,
                mc=model_connection_id, bmc=backup_model_connection_id,
                mi=memory_instance_id, pol=json.dumps(policy),
                cb=json.dumps(capability_bindings or {}), st=source_type,
                rc=json.dumps(runtime))
            self._sync_skill_distributions(
                con, owner, did, capability_bindings or {})
            return {'id': did, 'publication_id': publication_id,
                    'version_id': rows[0][0], 'endpoint_token': token,
                    'revision_id': rid, 'generation': 1,
                    'service_mode': mode, 'memory_scope': memory_scope,
                    'session_store_id': store_id,
                    'model_connection_id': model_connection_id,
                    'memory_instance_id': memory_instance_id,
                    'memory_policy': policy,
                    'capability_bindings': capability_bindings or {},
                    'source_type': source_type, 'runtime_config': runtime,
                    'backup_model_connection_id': backup_model_connection_id,
                    'identity_id': identity_id}

    def list_deployments(self, owner, agent_id=None):
        with self.ledger._tx() as con:
            if agent_id:
                rows = con.run(
                    """SELECT d.id,d.agent_id,d.name,d.publication_id,d.active_version_id,
                              d.generation,d.state,d.created_at,d.updated_at,
                              d.service_mode,d.memory_scope,
                              (SELECT s.id FROM session_stores s WHERE s.deployment_id=d.id)
                         FROM agent_deployments d
                        WHERE d.state!='DELETED' AND d.state!='DEBUG' AND d.owner_id=:o AND d.agent_id=:a
                        ORDER BY d.created_at""",
                    o=owner, a=agent_id)
            else:
                rows = con.run(
                    """SELECT d.id,d.agent_id,d.name,d.publication_id,d.active_version_id,
                              d.generation,d.state,d.created_at,d.updated_at,
                              d.service_mode,d.memory_scope,
                              (SELECT s.id FROM session_stores s WHERE s.deployment_id=d.id)
                         FROM agent_deployments d
                        WHERE d.state!='DELETED' AND d.state!='DEBUG' AND d.owner_id=:o
                        ORDER BY d.created_at""", o=owner)
            return [{'id': r[0], 'agent_id': r[1], 'name': r[2],
                     'publication_id': r[3], 'active_version_id': r[4],
                     'generation': r[5], 'state': r[6], 'created_at': r[7],
                     'updated_at': r[8], 'service_mode': r[9],
                     'memory_scope': r[10], 'session_store_id': r[11]}
                    for r in rows]

    def get_identity(self, owner, deployment_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT i.id,i.name,i.state,i.scopes,i.created_at,i.updated_at,
                          d.name
                     FROM agent_identities i
                     JOIN agent_deployments d ON d.id=i.deployment_id
                    WHERE i.deployment_id=:d AND i.owner_id=:o""",
                d=deployment_id, o=owner)
        if not rows:
            raise ProductError('agent identity not found')
        r = rows[0]
        return {'id': r[0], 'name': r[1], 'state': r[2], 'scopes': r[3] or {},
                'created_at': r[4], 'updated_at': r[5],
                'deployment_name': r[6]}

    def ensure_identity(self, owner, deployment_id):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT d.identity_id,r.model_connection_id,r.memory_instance_id,
                          r.capability_bindings,d.name
                     FROM agent_deployments d
                     LEFT JOIN agent_service_revisions r
                       ON r.deployment_id=d.id AND r.generation=d.generation
                    WHERE d.id=:d AND d.owner_id=:o AND d.state!='DELETED'""",
                d=deployment_id, o=owner)
            if not rows:
                raise ProductError('deployment not found')
            if not rows[0][0]:
                r = rows[0]
                identity_id = 'idv-' + deployment_id
                caps = r[3] or {}
                scopes = {'model': bool(r[1]), 'memory': bool(r[2]),
                          'mcp': len(caps.get('mcp_external') or []),
                          'sandbox': len(caps.get('tool_version_ids') or []),
                          'knowledge': len(caps.get('knowledge_version_ids') or []),
                          'skills': len(caps.get('skill_version_ids') or [])}
                con.run(
                    """INSERT INTO agent_identities(id,owner_id,deployment_id,name,scopes)
                       VALUES(:i,:o,:d,:n,CAST(:s AS jsonb))
                       ON CONFLICT (deployment_id) DO NOTHING""",
                    i=identity_id, o=owner, d=deployment_id, n=r[4],
                    s=json.dumps(scopes))
                con.run("UPDATE agent_deployments SET identity_id=:i WHERE id=:d",
                        i=identity_id, d=deployment_id)
        return self.get_identity(owner, deployment_id)

    def deployment_runtime_config(self, deployment_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT r.runtime_config FROM agent_deployments d
                     LEFT JOIN agent_service_revisions r
                       ON r.deployment_id=d.id AND r.generation=d.generation
                    WHERE d.id=:d AND d.state!='DELETED'""",
                d=deployment_id)
        return (rows[0][0] if rows else {}) or {}

    @staticmethod
    def _sync_skill_distributions(con, owner, deployment_id, bindings):
        desired = list((bindings or {}).get('skill_version_ids') or [])
        con.run("""UPDATE skill_distributions SET state='REVOKED',updated_at=now()
                    WHERE owner_id=:o AND deployment_id=:d AND state='ACTIVE'
                      AND NOT (skill_version_id = ANY(CAST(:ids AS text[])))""",
                o=owner, d=deployment_id, ids=desired)
        for version_id in desired:
            con.run("""INSERT INTO skill_distributions(
                           id,owner_id,skill_version_id,deployment_id,state)
                       VALUES(:i,:o,:v,:d,'ACTIVE')
                       ON CONFLICT (skill_version_id,deployment_id)
                       DO UPDATE SET state='ACTIVE',updated_at=now()""",
                    i=_id(), o=owner, v=version_id, d=deployment_id)

    def skill_distribution_active(self, owner, deployment_id, version_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT 1 FROM skill_distributions
                    WHERE owner_id=:o AND deployment_id=:d
                      AND skill_version_id=:v AND state='ACTIVE'""",
                o=owner, d=deployment_id, v=version_id)
        return bool(rows)

    def set_identity_state(self, owner, deployment_id, action):
        state = {'disable': 'DISABLED', 'restore': 'ACTIVE'}.get(action)
        if not state:
            raise ProductError('identity action must be disable or restore')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """UPDATE agent_identities SET state=:s,updated_at=now()
                    WHERE deployment_id=:d AND owner_id=:o RETURNING id""",
                s=state, d=deployment_id, o=owner)
            if not rows:
                raise ProductError('agent identity not found')
        return {'id': rows[0][0], 'state': state}

    def identity_active(self, identity_id):
        if not identity_id:
            return True
        with self.ledger._tx() as con:
            rows = con.run(
                "SELECT state FROM agent_identities WHERE id=:i",
                i=identity_id)
        return bool(rows) and rows[0][0] == 'ACTIVE'

    def get_deployment(self, owner, deployment_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT d.id,d.agent_id,d.owner_id,d.name,d.publication_id,
                          d.active_version_id,d.generation,d.state,d.created_at,
                          d.updated_at,d.service_mode,d.memory_scope,
                          (SELECT s.id FROM session_stores s WHERE s.deployment_id=d.id)
                     FROM agent_deployments d
                    WHERE d.id=:i AND d.owner_id=:o AND d.tenant_id=:t""",
                i=deployment_id, o=owner, t=_effective_tenant())
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2], 'name': r[3],
                    'publication_id': r[4], 'active_version_id': r[5],
                    'generation': r[6], 'state': r[7], 'created_at': r[8],
                    'updated_at': r[9], 'service_mode': r[10],
                    'memory_scope': r[11], 'session_store_id': r[12]}

    def list_service_revisions(self, owner, deployment_id):
        if not self.get_deployment(owner, deployment_id):
            raise ProductError('deployment not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT r.id,r.generation,r.publication_id,r.version_id,
                          r.previous_revision_id,r.action,r.actor_user_id,r.reason,
                          r.created_at,v.seq,r.model_connection_id,r.memory_instance_id,
                          r.memory_policy,r.capability_bindings,
                          r.source_type,r.runtime_config,r.backup_model_connection_id
                     FROM agent_service_revisions r
                     LEFT JOIN agent_versions v ON v.id=r.version_id
                    WHERE r.deployment_id=:d AND r.owner_id=:o
                    ORDER BY r.generation DESC""", d=deployment_id, o=owner)
            return [{'id': r[0], 'generation': r[1], 'publication_id': r[2],
                     'version_id': r[3], 'previous_revision_id': r[4],
                     'action': r[5], 'actor_user_id': r[6],
                     'reason': r[7], 'created_at': r[8], 'version_seq': r[9],
                     'model_connection_id': r[10], 'memory_instance_id': r[11],
                     'memory_policy': r[12] or {},
                     'capability_bindings': r[13] or {},
                     'source_type': r[14], 'runtime_config': r[15] or {},
                     'backup_model_connection_id': r[16]}
                    for r in rows]

    def deployment_by_token(self, deployment_id, token):
        if not token:
            return None
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,active_version_id,state
                     FROM agent_deployments WHERE id=:i AND endpoint_token_hash=:h""",
                i=deployment_id, h=_sha(token))
            if not rows or rows[0][4] != 'ACTIVE':
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2],
                    'active_version_id': r[3], 'state': r[4]}

    # ------------------------------------------------------- session stores
    def list_session_stores(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.id,s.name,s.deployment_id,d.name,d.service_mode,
                          s.store_type,s.state,s.retention_days,s.quota_sessions,
                          s.created_at,
                          count(se.id) FILTER (WHERE se.state='ACTIVE'),
                          count(se.id),
                          count(DISTINCT se.end_user_id)
                     FROM session_stores s
                     JOIN agent_deployments d ON d.id=s.deployment_id
                     LEFT JOIN agent_sessions se ON se.session_store_id=s.id
                    WHERE s.owner_id=:o AND d.state='ACTIVE'
                    GROUP BY s.id,s.name,s.deployment_id,d.name,d.service_mode,
                             s.store_type,s.state,s.retention_days,
                             s.quota_sessions,s.created_at
                    ORDER BY s.created_at DESC""", o=owner)
        return [{'id': r[0], 'name': r[1], 'deployment_id': r[2],
                 'deployment_name': r[3], 'service_mode': r[4],
                 'store_type': r[5], 'state': r[6],
                 'retention_days': int(r[7]), 'quota_sessions': int(r[8]),
                 'created_at': r[9], 'active_sessions': int(r[10]),
                 'total_sessions': int(r[11]), 'end_users': int(r[12])}
                for r in rows]

    def get_session_store(self, owner, store_id):
        stores = [store for store in self.list_session_stores(owner)
                  if store['id'] == store_id]
        if not stores:
            raise ProductError('session store not found')
        return stores[0]

    def get_project_detail(self, owner, project_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT p.id,p.name,p.external_ref,p.state,p.created_at,
                          d.id,d.name,d.service_mode
                     FROM projects p JOIN agent_deployments d ON d.id=p.deployment_id
                    WHERE p.id=:i AND p.owner_id=:o""", i=project_id, o=owner)
            if not rows:
                raise ProductError('project not found')
            r = rows[0]
            sessions = con.run(
                """SELECT id,title,end_user_id,state,created_at
                     FROM agent_sessions
                    WHERE project_id=:i AND owner_id=:o
                    ORDER BY created_at DESC LIMIT 100""", i=project_id, o=owner)
            files = con.run(
                """SELECT f.session_id,s.title,f.name,f.bytes,f.artifact
                     FROM session_files f JOIN agent_sessions s ON s.id=f.session_id
                    WHERE s.project_id=:i AND s.owner_id=:o AND f.deleted=FALSE
                    ORDER BY s.created_at,f.name""", i=project_id, o=owner)
        sessions_out = [{'id': s[0], 'title': s[1],
                         'end_user_id': s[2], 'state': s[3],
                         'created_at': s[4]} for s in sessions]
        grouped = {}
        for session_id, title, name, bytes_, artifact in files:
            grouped.setdefault(session_id, {'title': title, 'files': []})
            grouped[session_id]['files'].append(
                {'name': name, 'bytes': bytes_, 'artifact': artifact})
        return {'id': r[0], 'name': r[1], 'external_ref': r[2],
                'state': r[3], 'created_at': r[4],
                'deployment_id': r[5], 'deployment_name': r[6],
                'service_mode': r[7],
                'sessions': sessions_out,
                'workspace': [{'session_id': sid, 'title': info['title'],
                               'files': info['files']}
                              for sid, info in grouped.items()]}

    def list_projects(self, owner, deployment_id):
        if not self.get_deployment(owner, deployment_id):
            raise ProductError('deployment not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,deployment_id,name,external_ref,state,created_at
                     FROM projects WHERE deployment_id=:d AND owner_id=:o
                    ORDER BY created_at""", d=deployment_id, o=owner)
        return [{'id': r[0], 'deployment_id': r[1], 'name': r[2],
                 'external_ref': r[3], 'state': r[4], 'created_at': r[5]}
                for r in rows]

    def create_project(self, owner, deployment_id, name, external_ref=''):
        name = str(name or '').strip()
        if not name or len(name.encode()) > 120:
            raise ProductError('project name required (<=120 bytes)')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            deployment = con.run(
                """SELECT service_mode FROM agent_deployments
                    WHERE id=:d AND owner_id=:o AND state='ACTIVE'""",
                d=deployment_id, o=owner)
            if not deployment:
                raise ProductError('deployment not found or not active')
            if deployment[0][0] != 'session':
                raise ProductError('projects are only available in session mode')
            pid = _id()
            con.run(
                """INSERT INTO projects(tenant_id,id,owner_id,deployment_id,name,external_ref,
                       memory_scope_key,workspace_key)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:d,:n,:r,:m,:w)""",
                i=pid, o=owner, d=deployment_id, n=name,
                r=str(external_ref or '')[:300], m='project:' + pid,
                w='project:' + pid)
            return {'id': pid, 'deployment_id': deployment_id,
                    'name': name, 'external_ref': str(external_ref or ''),
                    'state': 'ACTIVE'}

    def switch_deployment(self, owner, deployment_id, publication_id,
                          actor_id=None, reason='', revision_action='SWITCH', *,
                          model_connection_id=_UNSET, memory_instance_id=_UNSET,
                          memory_policy=_UNSET, capability_bindings=_UNSET,
                          source_type=_UNSET, runtime_config=_UNSET,
                          backup_model_connection_id=_UNSET,
                          expected_generation=None, _release_ticket_id=None, _candidate_revision=None):
        if revision_action not in ('SWITCH', 'ROLLBACK'):
            raise ProductError('invalid revision action')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'deployments', deployment_id)
            rows = con.run(
                """SELECT d.generation,p.version_id,d.agent_id
                     FROM agent_deployments d
                     JOIN agent_publications p
                       ON p.id=:p AND p.owner_id=:o AND p.state='ONLINE'
                      AND p.agent_id=d.agent_id
                    WHERE d.id=:d AND d.owner_id=:o
                    FOR UPDATE OF d""",
                p=publication_id, o=owner, d=deployment_id)
            if not rows:
                raise ProductError('online publication not found for this deployment')
            generation, vid, _agent = rows[0]
            if expected_generation is not None and int(generation) != expected_generation:
                raise ProductError('deployment changed; refresh before releasing')
            if _release_ticket_id is not None:
                ticket = con.run(
                    """SELECT state FROM release_tickets
                       WHERE id=:i AND owner_id=:o AND tenant_id=:t
                         AND deployment_id=:d AND publication_id=:p
                         AND target_version_id=:v AND recovery_protocol=1
                       FOR UPDATE""",
                    i=_release_ticket_id, o=owner, t=_effective_tenant(),
                    d=deployment_id, p=publication_id, v=vid)
                if not ticket or ticket[0][0] != 'RUNNING':
                    raise ProductError('release ticket is no longer running')
            if _candidate_revision is not None:
                candidate = con.run('SELECT revision,source_version_id FROM service_candidates WHERE deployment_id=:d AND owner_id=:o FOR UPDATE',d=deployment_id,o=owner)
                if not candidate or candidate[0][0] != _candidate_revision or candidate[0][1] != vid:
                    raise ProductError('candidate changed; refresh before releasing')
            require_active(con, owner, 'agents', _agent)
            previous = con.run(
                """SELECT id,model_connection_id,memory_instance_id,memory_policy,
                          capability_bindings,source_type,runtime_config,
                          backup_model_connection_id
                     FROM agent_service_revisions
                    WHERE deployment_id=:d ORDER BY generation DESC LIMIT 1""",
                d=deployment_id)
            previous_id = previous[0][0] if previous else None
            if model_connection_id is _UNSET:
                model_connection_id = previous[0][1] if previous else None
            if memory_instance_id is _UNSET:
                memory_instance_id = previous[0][2] if previous else None
            if memory_policy is _UNSET:
                memory_policy = previous[0][3] if previous else {}
            policy = self._memory_policy(memory_policy) if memory_instance_id else {}
            if memory_instance_id:
                bound = con.run(
                    """SELECT deployment_id FROM memory_instances
                        WHERE id=:i AND owner_id=:o FOR UPDATE""",
                    i=memory_instance_id, o=owner)
                if not bound:
                    raise ProductError('memory instance not found')
                if bound[0][0] and bound[0][0] != deployment_id:
                    raise ProductError(
                        'memory instance is already bound to another service')
            old_mi = previous[0][2] if previous else None
            if old_mi and memory_instance_id is not None and memory_instance_id != old_mi:
                # Switch to a different instance: release the old occupant.
                con.run(
                    """UPDATE memory_instances SET deployment_id=NULL,updated_at=now()
                        WHERE id=:i AND deployment_id=:d""",
                    i=old_mi, d=deployment_id)
            elif old_mi and memory_instance_id is None:
                # Explicit unbind (A->None): the service revision is recorded as
                # unbound, so the old instance must be freed in the same
                # transaction.  Otherwise it stays occupied and a later rebind
                # of the same service (or another service claiming it) breaks
                # the memory_instances_one_deployment uniqueness constraint.
                con.run(
                    """UPDATE memory_instances SET deployment_id=NULL,updated_at=now()
                        WHERE id=:i AND deployment_id=:d""",
                    i=old_mi, d=deployment_id)
            if memory_instance_id:
                con.run(
                    """UPDATE memory_instances SET deployment_id=:d,updated_at=now()
                        WHERE id=:i""", d=deployment_id, i=memory_instance_id)
            if capability_bindings is _UNSET:
                capability_bindings = previous[0][4] if previous else {}
            if not isinstance(capability_bindings, dict):
                raise ProductError('capability_bindings must be an object')
            if source_type is _UNSET:
                source_type = previous[0][5] if previous else 'harness'
            if runtime_config is _UNSET:
                runtime_config = previous[0][6] if previous else {}
            if backup_model_connection_id is _UNSET:
                backup_model_connection_id = previous[0][7] if previous else None
            self._require_model_connection(con, owner, backup_model_connection_id)
            if (backup_model_connection_id and
                    backup_model_connection_id == model_connection_id):
                raise ProductError('backup model must differ from primary')
            if source_type not in ('harness', 'custom'):
                raise ProductError('source_type must be harness or custom')
            runtime = self._runtime_config(runtime_config)
            if runtime.get('network_mode') in ('vpc', 'both'):
                self._require_vpc(con, owner, runtime['network_config']['vpc_id'])
            if source_type == 'custom' and not runtime.get('image_ref'):
                raise ProductError('custom runtime requires image_ref')
            self._require_model_connection(con, owner, model_connection_id)
            self._require_memory_instance(con, owner, memory_instance_id)
            self._validate_release_dependencies(con, owner, vid)
            if not self.check_quota(owner, 'versions_per_agent', increment=0,
                                    connection=con, agent_id=_agent):
                raise ProductError('version quota exceeded')
            next_gen = int(generation) + 1
            rid = _id()
            con.run(
                """INSERT INTO agent_service_revisions(
                       tenant_id,id,deployment_id,owner_id,generation,publication_id,version_id,
                       previous_revision_id,action,actor_user_id,reason,model_connection_id,memory_instance_id,memory_policy,capability_bindings,source_type,runtime_config,backup_model_connection_id)
                   VALUES(current_setting('app.tenant_id'),:i,:d,:o,:g,:p,:v,:prev,:act,:a,:r,:mc,:mi,CAST(:pol AS jsonb),CAST(:cb AS jsonb),:st,CAST(:rc AS jsonb),:bmc)""",
                i=rid, d=deployment_id, o=owner, g=next_gen, p=publication_id,
                v=vid, prev=previous_id, act=revision_action, a=actor_id,
                r=str(reason or '')[:500],
                mc=model_connection_id, bmc=backup_model_connection_id,
                mi=memory_instance_id,
                pol=json.dumps(policy), cb=json.dumps(capability_bindings or {}),
                st=source_type, rc=json.dumps(runtime))
            con.run(
                """UPDATE agent_deployments SET publication_id=:p, active_version_id=:v,
                       generation=:g, updated_at=now()
                    WHERE id=:d AND owner_id=:o""",
                p=publication_id, v=vid, g=next_gen, d=deployment_id, o=owner)
            self._sync_skill_distributions(
                con, owner, deployment_id, capability_bindings or {})
            if _release_ticket_id is not None:
                # This commits with the revision and active-version switch.
                con.run(
                    """UPDATE release_tickets SET state='SUCCEEDED',revision_id=:r,
                           finished_at=now(),error=NULL WHERE id=:i""",
                    i=_release_ticket_id, r=rid)
            return {'version_id': vid, 'revision_id': rid, 'generation': next_gen,
                    'model_connection_id': model_connection_id,
                    'memory_instance_id': memory_instance_id,
                    'memory_policy': policy,
                    'capability_bindings': capability_bindings or {},
                    'source_type': source_type, 'runtime_config': runtime,
                    'backup_model_connection_id': backup_model_connection_id}

    # -------------------------------------------------------- releases
    @staticmethod
    def _release_row(r):
        return {'id': r[0], 'deployment_id': r[1], 'publication_id': r[2],
                'target_version_id': r[3], 'previous_revision_id': r[4],
                'revision_id': r[5], 'action': r[6], 'state': r[7],
                'traffic_percent': int(r[8]), 'reason': r[9],
                'actor_user_id': r[10], 'error': r[11], 'created_at': r[12],
                'finished_at': r[13], 'target_version_seq': r[14],
                'revision_generation': r[15]}

    def release(self, owner, deployment_id, publication_id, actor_id=None,
                reason='', action='RELEASE', expected_generation=None, **binding):
        """Create a release ticket, then switch the service revision.

        The ticket is committed first so a rejected release still leaves an
        operator-visible FAILED record.  The switch itself keeps its existing
        atomic revision/generation semantics.
        """
        if action not in ('RELEASE', 'ROLLBACK'):
            raise ProductError('release action must be RELEASE|ROLLBACK')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT d.generation FROM agent_deployments d
                    WHERE d.id=:d AND d.owner_id=:o AND d.tenant_id=:t
                      AND d.state='ACTIVE' FOR UPDATE""",
                d=deployment_id, o=owner, t=_effective_tenant())
            if not rows:
                raise ProductError('deployment not found or not active')
            generation = int(rows[0][0])
            if expected_generation is not None and generation != expected_generation:
                raise ProductError('deployment changed; refresh before releasing')
            target = con.run(
                """SELECT p.version_id FROM agent_publications p
                     JOIN agent_deployments d ON d.agent_id=p.agent_id
                    WHERE p.id=:p AND p.owner_id=:o AND p.state='ONLINE'
                      AND d.id=:d""",
                p=publication_id, o=owner, d=deployment_id)
            if not target:
                raise ProductError('online publication not found for this deployment')
            previous = con.run(
                """SELECT id FROM agent_service_revisions
                    WHERE deployment_id=:d ORDER BY generation DESC LIMIT 1""",
                d=deployment_id)
            ticket_id = _id()
            con.run(
                """INSERT INTO release_tickets(
                       id,tenant_id,owner_id,deployment_id,publication_id,
                       target_version_id,previous_revision_id,action,state,
                       traffic_percent,reason,actor_user_id,recovery_protocol)
                   VALUES(:i,:t,:o,:d,:p,:v,:prev,:a,'RUNNING',100,:r,:actor,1)""",
                i=ticket_id, t=_effective_tenant(), o=owner, d=deployment_id,
                p=publication_id, v=target[0][0],
                prev=previous[0][0] if previous else None,
                a=action, r=str(reason or '')[:500], actor=actor_id)
        try:
            result = self.switch_deployment(
                owner, deployment_id, publication_id, actor_id=actor_id,
                reason=reason,
                revision_action='ROLLBACK' if action == 'ROLLBACK' else 'SWITCH',
                expected_generation=generation,
                _release_ticket_id=ticket_id,
                **binding)
        except Exception as exc:
            with self.ledger._tx() as con:
                con.run(
                    """UPDATE release_tickets SET state='FAILED',error=:e,
                           finished_at=now()
                        WHERE id=:i AND state='RUNNING'""",
                    e=str(exc)[:500], i=ticket_id)
            raise
        result.update({'release_id': ticket_id, 'action': action,
                       'state': 'SUCCEEDED'})
        return result

    def cancel_release(self, owner, release_id):
        ticket=self.get_release(owner,release_id)
        with self.ledger._tx() as con:
            lock_owner(con,owner)
            con.run('SELECT id FROM agent_deployments WHERE id=:d AND owner_id=:o FOR UPDATE',d=ticket['deployment_id'],o=owner)
            rows=con.run('SELECT state,recovery_protocol FROM release_tickets WHERE id=:i AND owner_id=:o FOR UPDATE',i=release_id,o=owner)
            if not rows or rows[0][0]!='RUNNING' or rows[0][1]!=1:
                raise ProductError('only an unapplied protocol-1 RUNNING release can be cancelled; use rollback after success')
            con.run("UPDATE release_tickets SET state='CANCELLED',error='cancelled before switch',finished_at=now() WHERE id=:i",i=release_id)
        return {'id':release_id,'state':'CANCELLED'}

    def recover_stale_releases(self, timeout_seconds=600, limit=100):
        """Observe stale tickets; never replay a release or change its revision.

        Protocol 1 commits the switch and success together, so a locked RUNNING
        row proves no committed switch. Legacy tickets lack that guarantee.
        """
        timeout_seconds = max(1, int(timeout_seconds))
        with self.ledger._tx() as con:
            candidates = con.run(
                """SELECT id,owner_id,deployment_id FROM release_tickets
                   WHERE tenant_id=:t AND state='RUNNING'
                     AND created_at < now() - :age * interval '1 second'
                   ORDER BY created_at,id LIMIT :l""",
                t=_effective_tenant(), age=timeout_seconds,
                l=max(1, min(500, int(limit))))
        counts = {'FAILED': 0, 'UNKNOWN': 0}
        for ticket_id, owner, deployment_id in candidates:
            try:
                with self.ledger._tx() as con:
                    con.run("SET LOCAL lock_timeout='2s'")
                    # Match release lock order; a live switch must finish first.
                    lock_owner(con, owner)
                    con.run("""SELECT id FROM agent_deployments
                               WHERE id=:d AND owner_id=:o AND tenant_id=:t FOR UPDATE""",
                            d=deployment_id, o=owner, t=_effective_tenant())
                    rows = con.run(
                        """SELECT recovery_protocol,revision_id FROM release_tickets
                           WHERE id=:i AND tenant_id=:t AND state='RUNNING'
                             AND created_at < now() - :age * interval '1 second'
                           FOR UPDATE""",
                        i=ticket_id, t=_effective_tenant(), age=timeout_seconds)
                    if not rows:
                        continue
                    protocol, revision_id = rows[0]
                    state = 'FAILED' if protocol == 1 and revision_id is None else 'UNKNOWN'
                    error = ('release interrupted before atomic switch; no change applied'
                             if state == 'FAILED' else
                             'legacy release outcome unknown; inspect revision history before retrying')
                    con.run(
                        """UPDATE release_tickets SET state=:s,error=:e,finished_at=now()
                           WHERE id=:i AND state='RUNNING'""",
                        s=state, e=error, i=ticket_id)
                counts[state] += 1
            except Exception:
                log.exception('release recovery deferred for %s', ticket_id)
        return counts

    def rollback(self, owner, deployment_id, actor_id=None, reason='', expected_generation=None):
        """Release the revision before the current one as a new revision.

        The full historical revision (publication, primary/backup model,
        memory instance/policy, capability bindings, source type and runtime
        config) is restored so a rollback is a genuine revision restore, not
        the current runtime config with an older version id.  Explicit nulls
        are preserved: unbinding memory stays unbound.
        """
        deployment = self.get_deployment(owner, deployment_id)
        if not deployment or deployment.get('state') != 'ACTIVE':
            raise ProductError('deployment not found or not active')
        if expected_generation is not None and int(deployment['generation']) != expected_generation:
            raise ProductError('deployment changed; refresh before releasing')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT r.publication_id,r.generation,
                          r.model_connection_id,r.memory_instance_id,
                          r.memory_policy,r.capability_bindings,
                          r.source_type,r.runtime_config,
                          r.backup_model_connection_id
                     FROM agent_service_revisions r
                    WHERE r.deployment_id=:d AND r.owner_id=:o
                      AND r.generation < :g
                    ORDER BY r.generation DESC LIMIT 1""",
                d=deployment_id, o=owner, g=int(deployment['generation']))
        if not rows:
            raise ProductError('no previous revision to roll back to')
        r = rows[0]
        return self.release(owner, deployment_id, r[0],
                            actor_id=actor_id,
                            reason=reason or ('回退到 r%d' % int(r[1])),
                            action='ROLLBACK',
                            expected_generation=int(deployment['generation']),
                            model_connection_id=r[2],
                            memory_instance_id=r[3],
                            memory_policy=r[4] or {},
                            capability_bindings=r[5] or {},
                            source_type=r[6] or 'harness',
                            runtime_config=r[7] or {},
                            backup_model_connection_id=r[8])

    def list_releases(self, owner, deployment_id, limit=100):
        if not self.get_deployment(owner, deployment_id):
            raise ProductError('deployment not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.deployment_id,t.publication_id,
                          t.target_version_id,t.previous_revision_id,t.revision_id,
                          t.action,t.state,t.traffic_percent,t.reason,
                          t.actor_user_id,t.error,t.created_at,t.finished_at,
                          v.seq,r.generation
                     FROM release_tickets t
                     LEFT JOIN agent_versions v ON v.id=t.target_version_id
                     LEFT JOIN agent_service_revisions r ON r.id=t.revision_id
                    WHERE t.deployment_id=:d AND t.owner_id=:o
                    ORDER BY t.created_at DESC LIMIT :l""",
                d=deployment_id, o=owner, l=max(1, min(500, int(limit))))
        return [self._release_row(r) for r in rows]

    def get_release(self, owner, release_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.deployment_id,t.publication_id,
                          t.target_version_id,t.previous_revision_id,t.revision_id,
                          t.action,t.state,t.traffic_percent,t.reason,
                          t.actor_user_id,t.error,t.created_at,t.finished_at,
                          v.seq,r.generation
                     FROM release_tickets t
                     LEFT JOIN agent_versions v ON v.id=t.target_version_id
                     LEFT JOIN agent_service_revisions r ON r.id=t.revision_id
                    WHERE t.id=:i AND t.owner_id=:o""",
                i=release_id, o=owner)
        if not rows:
            raise ProductError('release not found')
        return self._release_row(rows[0])

    # ------------------------------------------------------ applications
    def issue_end_user_access(self, principal, session_id, widget_origin=None):
        token = ('aow_' if widget_origin else 'aou_') + secrets.token_urlsafe(32)
        with self.ledger._tx() as con:
            lock_owner(con, principal['owner_id'])
            rows = con.run(
                """INSERT INTO end_user_access_tokens(tenant_id,token_hash, credential_id, session_id, expires_at, widget_origin)
                   SELECT d.tenant_id,:h,c.id,s.id,now() + interval '15 minutes',:origin::text
                   FROM agent_sessions s
                   JOIN customer_applications a ON a.id=s.application_id
                   JOIN application_credentials c ON c.application_id=a.id AND c.id=:c
                   JOIN application_deployments b ON b.application_id=a.id AND b.deployment_id=s.deployment_id
                   JOIN agent_deployments d ON d.id=b.deployment_id AND d.owner_id=s.owner_id
                   WHERE s.id=:s AND s.owner_id=:o AND s.end_user_id=:u AND s.state='ACTIVE'
                     AND s.deployment_id=:d AND a.id=:a AND a.state='ACTIVE' AND d.state='ACTIVE'
                     AND c.state='ACTIVE' AND (c.expires_at IS NULL OR c.expires_at>now())
                     AND (:origin::text IS NULL OR EXISTS (
                         SELECT 1 FROM application_ui_profiles p WHERE p.application_id=a.id
                           AND p.state='ACTIVE' AND :origin::text=ANY(p.allowed_origins)))
                   RETURNING expires_at""",
                h=_sha(token), c=principal['credential_id'], s=session_id,
                o=principal['owner_id'], u=principal['end_user_id'], d=principal['id'],
                a=principal['application_id'], origin=widget_origin)
            if not rows:
                return None
        return {'token': token, 'expires_at': rows[0][0], 'session_id': session_id}

    def end_user_access(self, token, deployment_id, widget_origin=None):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.owner_id,s.application_id,s.end_user_id,s.id,
                          a.tenant_id
                   FROM end_user_access_tokens t
                   JOIN agent_sessions s ON s.id=t.session_id
                   JOIN customer_applications a ON a.id=s.application_id AND a.owner_id=s.owner_id
                   JOIN application_credentials c ON c.id=t.credential_id AND c.application_id=a.id
                   JOIN application_deployments b ON b.application_id=a.id AND b.deployment_id=s.deployment_id
                   JOIN agent_deployments d ON d.id=b.deployment_id AND d.owner_id=s.owner_id
                   WHERE t.token_hash=:h AND t.expires_at>now() AND t.revoked_at IS NULL
                     AND s.deployment_id=:d AND s.state='ACTIVE' AND a.state='ACTIVE' AND d.state='ACTIVE'
                     AND t.widget_origin IS NOT DISTINCT FROM :origin::text
                     AND (t.widget_origin IS NULL OR EXISTS (
                         SELECT 1 FROM application_ui_profiles p WHERE p.application_id=a.id
                           AND p.state='ACTIVE' AND t.widget_origin=ANY(p.allowed_origins)))
                     AND c.state='ACTIVE' AND (c.expires_at IS NULL OR c.expires_at>now())""",
                h=_sha(token), d=deployment_id, origin=widget_origin)
        if not rows:
            return None
        owner, app, end_user, session_id, tenant = rows[0]
        return {'kind':'browser', 'id':deployment_id, 'owner_id':owner,
                'application_id':app, 'end_user_id':end_user,
                'session_id':session_id, 'tenant_id':tenant}

    def widget_origins(self, application_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT p.allowed_origins FROM application_ui_profiles p
                   JOIN customer_applications a ON a.id=p.application_id
                   WHERE a.id=:a AND a.state='ACTIVE' AND p.state='ACTIVE'""",
                a=application_id)
        return rows[0][0] if rows else []

    def create_application(self, owner, name):
        name = str(name or '').strip()
        if not name or len(name.encode()) > 120:
            raise ProductError('application name required (<=120 bytes)')
        with self.ledger._tx() as con:
            aid = _id()
            con.run(
                """INSERT INTO customer_applications(tenant_id,id,owner_id,name)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:n)""", i=aid, o=owner, n=name)
            return {'id': aid, 'name': name, 'state': 'ACTIVE'}

    def list_applications(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,state,created_at FROM customer_applications
                    WHERE owner_id=:o AND state!='DELETED' ORDER BY created_at""", o=owner)
            return [{'id': r[0], 'name': r[1], 'state': r[2],
                     'created_at': r[3]} for r in rows]

    def get_application(self, owner, application_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,name,state FROM customer_applications
                    WHERE id=:i AND owner_id=:o AND tenant_id=:t""",
                i=application_id, o=owner, t=_effective_tenant())
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'owner_id': r[1], 'name': r[2], 'state': r[3]}

    def get_ui_profile(self, owner, application_id):
        if not self.get_application(owner, application_id):
            return None
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT application_id,title,welcome,theme,features,
                          allowed_origins,state,updated_at
                     FROM application_ui_profiles WHERE application_id=:a""",
                a=application_id)
            if not rows:
                return {'application_id': application_id, 'title': '',
                        'welcome': '', 'theme': {}, 'features': {},
                        'allowed_origins': [], 'state': 'ACTIVE'}
            r = rows[0]
            return {'application_id': r[0], 'title': r[1], 'welcome': r[2],
                    'theme': r[3], 'features': r[4],
                    'allowed_origins': list(r[5] or []), 'state': r[6],
                    'updated_at': r[7]}

    def save_ui_profile(self, owner, application_id, title='', welcome='',
                        theme=None, features=None, allowed_origins=None):
        import urllib.parse
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        title = str(title or '')[:120]
        welcome = str(welcome or '')[:500]
        theme = theme if isinstance(theme, dict) else {}
        features = features if isinstance(features, dict) else {}
        features = {k: bool(features.get(k)) for k in
                    ('files', 'citations', 'streaming', 'uploads')}
        if allowed_origins is None:
            allowed_origins = []
        origin_limit = self._limit_value('app_ui_allowed_origins_max')
        if not isinstance(allowed_origins, list) or len(allowed_origins) > origin_limit:
            raise ProductError('allowed_origins must be a list of up to %d origins' % origin_limit)
        origins = []
        for origin in allowed_origins:
            if not isinstance(origin, str) or any(char.isspace() for char in origin):
                raise ProductError('invalid origin')
            try:
                parsed = urllib.parse.urlsplit(origin)
                port = parsed.port
            except ValueError as exc:
                raise ProductError('invalid origin') from exc
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ProductError('allowed_origins must be http(s) origins')
            if (parsed.username is not None or parsed.path not in ('', '/')
                    or parsed.query or parsed.fragment):
                raise ProductError('allowed_origins must not include a path')
            host = parsed.hostname.lower()
            if ':' in host:
                host = '[' + host + ']'
            default_port = 443 if parsed.scheme == 'https' else 80
            target = host if port in (None, default_port) else f'{host}:{port}'
            value = f'{parsed.scheme}://{target}'
            if value not in origins:
                origins.append(value)
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'applications', application_id)
            con.run(
                """INSERT INTO application_ui_profiles(
                       tenant_id,application_id,title,welcome,theme,features,allowed_origins)
                   VALUES(current_setting('app.tenant_id'),:a,:t,:w,(:th)::jsonb,(:f)::jsonb,:o)
                   ON CONFLICT (application_id) DO UPDATE SET
                       title=EXCLUDED.title, welcome=EXCLUDED.welcome,
                       theme=EXCLUDED.theme, features=EXCLUDED.features,
                       allowed_origins=EXCLUDED.allowed_origins,
                       updated_at=now()""",
                a=application_id, t=title, w=welcome,
                th=json.dumps(theme), f=json.dumps(features), o=origins)
        return self.get_ui_profile(owner, application_id)

    def issue_application_credential(self, owner, application_id, label='',
                                     ttl_seconds=0):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        token = secrets.token_urlsafe(32)
        cid = _id()
        ttl = int(ttl_seconds or 0)
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'applications', application_id)
            con.run(
                """INSERT INTO application_credentials(tenant_id,id,application_id,label,
                       token_hash,expires_at)
                   VALUES(current_setting('app.tenant_id'),:i,:a,:l,:h,
                     CASE WHEN :ttl > 0 THEN now() + make_interval(secs => :ttl)
                          ELSE NULL END)""",
                i=cid, a=application_id, l=str(label or '')[:80],
                h=_sha(token), ttl=ttl)
        return {'id': cid, 'token': token, 'expires_in': ttl}

    def list_application_credentials(self, owner, application_id):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,label,state,expires_at,created_at
                     FROM application_credentials WHERE application_id=:a
                    ORDER BY created_at""", a=application_id)
            return [{'id': r[0], 'label': r[1], 'state': r[2],
                     'expires_at': r[3], 'created_at': r[4]} for r in rows]

    def revoke_application_credential(self, owner, application_id, credential_id):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE application_credentials SET state='REVOKED'
                    WHERE id=:c AND application_id=:a AND state='ACTIVE'
                   RETURNING id""", c=credential_id, a=application_id)
            return bool(rows)

    def bind_application_deployment(self, owner, application_id, deployment_id):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'applications', application_id)
            dep = con.run(
                """SELECT 1 FROM agent_deployments
                    WHERE id=:d AND owner_id=:o AND state='ACTIVE'""",
                d=deployment_id, o=owner)
            if not dep:
                raise ProductError('deployment not found or not active')
            con.run(
                """INSERT INTO application_deployments(tenant_id,application_id,deployment_id)
                   VALUES(current_setting('app.tenant_id'),:a,:d) ON CONFLICT DO NOTHING""",
                a=application_id, d=deployment_id)
            return True

    def unbind_application_deployment(self, owner, application_id, deployment_id):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """DELETE FROM application_deployments
                    WHERE application_id=:a AND deployment_id=:d RETURNING 1""",
                a=application_id, d=deployment_id)
            return bool(rows)

    def list_application_deployments(self, owner, application_id):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT d.id,d.name,d.agent_id,d.active_version_id,d.state
                     FROM application_deployments ad
                     JOIN agent_deployments d ON d.id=ad.deployment_id
                    WHERE ad.application_id=:a AND d.owner_id=:o
                    ORDER BY ad.created_at""", a=application_id, o=owner)
            return [{'id': r[0], 'name': r[1], 'agent_id': r[2],
                     'active_version_id': r[3], 'state': r[4]} for r in rows]

    def application_by_token(self, token, deployment_id):
        """Resolve a server-side application credential scoped to a deployment."""
        if not token:
            return None
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT a.id,a.owner_id,a.name,c.id,a.tenant_id
                     FROM application_credentials c
                     JOIN customer_applications a ON a.id=c.application_id
                       AND a.tenant_id=c.tenant_id
                     JOIN application_deployments ad
                       ON ad.application_id=a.id AND ad.deployment_id=:d
                       AND ad.tenant_id=a.tenant_id
                     JOIN agent_deployments d ON d.id=ad.deployment_id
                       AND d.tenant_id=a.tenant_id AND d.owner_id=a.owner_id
                    WHERE c.token_hash=:h AND c.state='ACTIVE'
                      AND a.state='ACTIVE' AND d.state='ACTIVE'
                      AND (c.expires_at IS NULL OR c.expires_at > now())""",
                h=_sha(token), d=deployment_id)
            if not rows:
                return None
            r = rows[0]
            return {'application_id': r[0], 'owner_id': r[1],
                    'application_name': r[2], 'credential_id': r[3],
                    'tenant_id': r[4], 'deployment_id': deployment_id}

    def application_http_identity(self, token):
        """Resolve only the identity needed to enter the credential's tenant."""
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT a.tenant_id,a.id,a.owner_id,c.id
                     FROM application_credentials c
                     JOIN customer_applications a ON a.id=c.application_id
                                                 AND a.tenant_id=c.tenant_id
                    WHERE c.token_hash=:h""", h=_sha(token))
        if not rows:
            return None
        tenant, app, owner, credential = rows[0]
        return {"tenant_id": tenant, "application_id": app,
                "owner_id": owner, "credential_id": credential}

    def reserve_application_http(self, application_id, limit):
        """Share a single fixed-minute request budget across application credentials."""
        with self.ledger._tx() as con:
            now, retry = con.run(
                """SELECT floor(epoch/60)::bigint, 60-floor(mod(epoch,60))::int
                     FROM (SELECT extract(epoch FROM clock_timestamp()) AS epoch) sampled""")[0]
            rows = con.run(
                """INSERT INTO application_http_limits(application_id,tenant_id,minute,used)
                   VALUES(:a,current_setting('app.tenant_id'),:m,1)
                   ON CONFLICT(application_id) DO UPDATE SET
                       minute=EXCLUDED.minute,
                       used=CASE WHEN application_http_limits.minute=EXCLUDED.minute
                                 THEN application_http_limits.used+1 ELSE 1 END
                   WHERE application_http_limits.minute<EXCLUDED.minute
                      OR (application_http_limits.minute=EXCLUDED.minute
                          AND application_http_limits.used<:lim)
                   RETURNING used""", a=application_id, m=now, lim=limit)
        return None if rows else retry

    # -------------------------------------------------------------- sessions
    def create_session(self, owner, deployment_id, title='',
                       application_id=None, end_user_id=None, project_id=None,
                       *, worker_workspace=False):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            require_active(con, owner, 'deployments', deployment_id)
            if application_id:
                require_active(con, owner, 'applications', application_id)
            rows = con.run(
                """SELECT d.agent_id,d.active_version_id,d.state,r.id,
                          (SELECT s.id FROM session_stores s
                            WHERE s.deployment_id=d.id),d.service_mode,d.identity_id
                     FROM agent_deployments d LEFT JOIN agent_service_revisions r
                       ON r.deployment_id=d.id AND r.generation=d.generation
                    WHERE d.id=:d AND d.owner_id=:o""", d=deployment_id, o=owner)
            if not rows or rows[0][2] != 'ACTIVE':
                raise ProductError('deployment is not active')
            if worker_workspace and rows[0][5] != 'worker':
                raise ProductError('task workspaces require Worker mode')
            require_active(con, owner, 'agents', rows[0][0])
            store_id = rows[0][4]
            if not store_id:
                raise ProductError('session store missing for deployment')
            if project_id:
                if rows[0][5] != 'session':
                    raise ProductError('projects are only available in session mode')
                project = con.run(
                    """SELECT 1 FROM projects WHERE id=:p AND deployment_id=:d
                          AND owner_id=:o AND state='ACTIVE'""",
                    p=project_id, d=deployment_id, o=owner)
                if not project:
                    raise ProductError('project not found')
            if application_id:
                bound = con.run(
                    """SELECT 1 FROM application_deployments
                        WHERE application_id=:a AND deployment_id=:d""",
                    a=application_id, d=deployment_id)
                if not bound:
                    raise ProductError('deployment is not bound to the application')
            if not self.check_quota(owner, 'sessions_per_agent', connection=con, agent_id=rows[0][0]):
                raise ProductError('session quota exceeded')
            self.check_tenant_quota(connection=con, check_session=True,
                                    check_version=False, check_usage=False,
                                    increment=1)

            sid = _id()
            con.run(
                """INSERT INTO agent_sessions(tenant_id,id,agent_id,owner_id,deployment_id,
                       version_id,application_id,end_user_id,title,service_revision_id,
                       session_store_id,project_id,worker_workspace)
                   VALUES(current_setting('app.tenant_id'),:i,:a,:o,:d,:v,:app,:eu,:t,:sr,:store,:project,:worker)""",
                i=sid, a=rows[0][0], o=owner, d=deployment_id,
                v=rows[0][1], app=application_id, eu=end_user_id,
                t=title or '新会话', sr=rows[0][3], store=store_id,
                project=project_id, worker=worker_workspace)
            return {'id': sid, 'agent_id': rows[0][0], 'version_id': rows[0][1],
                    'deployment_id': deployment_id, 'revision': 1,
                    'state': 'ACTIVE', 'application_id': application_id,
                    'end_user_id': end_user_id, 'session_store_id': store_id,
                    'project_id': project_id, 'service_mode': rows[0][5],
                    'identity_id': rows[0][6], 'worker_workspace': worker_workspace}

    def get_session(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.id,s.agent_id,s.owner_id,s.deployment_id,s.version_id,
                          s.title,s.state,s.revision,s.created_at,s.closed_at,
                          s.application_id,s.end_user_id,s.session_store_id,
                          s.project_id,d.state,s.service_revision_id,
                          r.runtime_config,r.capability_bindings,
                          r.model_connection_id,r.memory_instance_id,s.worker_workspace,d.service_mode,
                          s.tenant_id
                     FROM agent_sessions s
                     LEFT JOIN agent_deployments d ON d.id=s.deployment_id
                     LEFT JOIN agent_service_revisions r
                       ON r.id=s.service_revision_id
                    WHERE s.id=:i AND s.owner_id=:o AND s.tenant_id=:t""",
                i=session_id, o=owner, t=_effective_tenant())
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2],
                    'deployment_id': r[3], 'version_id': r[4], 'title': r[5],
                    'state': r[6], 'revision': r[7], 'created_at': r[8],
                    'closed_at': r[9], 'application_id': r[10],
                    'end_user_id': r[11], 'session_store_id': r[12],
                    'project_id': r[13], 'debug': r[14] == 'DEBUG',
                    'service_revision_id': r[15],
                    'runtime_config': r[16] or {},
                    'capability_bindings': r[17] or {},
                    'model_connection_id': r[18],
                    'memory_instance_id': r[19], 'worker_workspace': r[20],
                    'service_mode': r[21], 'tenant_id': r[22]}

    def get_endpoint_session(self, owner, session_id, application_id=None,
                             end_user_id=None):
        """Scope an endpoint session to an app/end-user, or to legacy owner scope."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,owner_id,deployment_id,version_id,title,state,
                          revision,created_at,closed_at,application_id,end_user_id,
                          (SELECT r.model_connection_id FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT r.memory_instance_id FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT jsonb_build_object('engine', m.engine, 'model_connection_id', m.model_connection_id)
                             FROM agent_service_revisions r JOIN memory_instances m
                               ON m.id=r.memory_instance_id AND m.owner_id=r.owner_id
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT d.service_mode FROM agent_deployments d
                            WHERE d.id=agent_sessions.deployment_id),
                          (SELECT d.memory_scope FROM agent_deployments d
                            WHERE d.id=agent_sessions.deployment_id),
                          (SELECT r.memory_policy FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT r.capability_bindings FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT r.source_type FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT r.runtime_config FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT r.backup_model_connection_id FROM agent_service_revisions r
                            WHERE r.id=agent_sessions.service_revision_id
                              AND r.owner_id=agent_sessions.owner_id),
                          (SELECT d.identity_id FROM agent_deployments d
                            WHERE d.id=agent_sessions.deployment_id),
                          agent_sessions.project_id,
                          agent_sessions.tenant_id
                     FROM agent_sessions
                    WHERE id=:i AND owner_id=:o
                      AND (application_id IS NOT DISTINCT FROM CAST(:app AS TEXT))
                      AND (end_user_id IS NOT DISTINCT FROM CAST(:eu AS TEXT))""",
                i=session_id, o=owner, app=application_id, eu=end_user_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'agent_id': r[1], 'owner_id': r[2],
                    'deployment_id': r[3], 'version_id': r[4], 'title': r[5],
                    'state': r[6], 'revision': r[7], 'created_at': r[8],
                    'closed_at': r[9], 'application_id': r[10],
                    'end_user_id': r[11], 'model_connection_id': r[12],
                    'memory_instance_id': r[13], 'memory_instance': r[14],
                    'service_mode': r[15], 'memory_scope': r[16],
                    'memory_policy': r[17] or {},
                    'capability_bindings': r[18] or {},
                    'source_type': r[19], 'runtime_config': r[20] or {},
                    'backup_model_connection_id': r[21],
                    'identity_id': r[22], 'project_id': r[23],
                    'tenant_id': r[24]}

    def list_sessions(self, owner, agent_id=None, session_store_id=None):
        with self.ledger._tx() as con:
            if session_store_id:
                rows = con.run(
                    """SELECT s.id,s.agent_id,s.deployment_id,s.version_id,s.title,
                              s.state,s.revision,s.created_at,s.closed_at,
                              s.application_id,s.end_user_id,v.seq,
                              s.session_store_id,s.project_id
                         FROM agent_sessions s
                         LEFT JOIN agent_versions v ON v.id=s.version_id
                        WHERE s.owner_id=:o AND s.session_store_id=:store
                        ORDER BY s.created_at DESC LIMIT 500""",
                    o=owner, store=session_store_id)
            elif agent_id:
                rows = con.run(
                    """SELECT s.id,s.agent_id,s.deployment_id,s.version_id,s.title,
                              s.state,s.revision,s.created_at,s.closed_at,
                              s.application_id,s.end_user_id,v.seq,
                              s.session_store_id,s.project_id
                         FROM agent_sessions s
                         LEFT JOIN agent_versions v ON v.id=s.version_id
                        WHERE s.owner_id=:o AND s.agent_id=:a
                        ORDER BY s.created_at DESC""",
                    o=owner, a=agent_id)
            else:
                rows = con.run(
                    """SELECT s.id,s.agent_id,s.deployment_id,s.version_id,s.title,
                              s.state,s.revision,s.created_at,s.closed_at,
                              s.application_id,s.end_user_id,v.seq,
                              s.session_store_id,s.project_id
                         FROM agent_sessions s
                         LEFT JOIN agent_versions v ON v.id=s.version_id
                        WHERE s.owner_id=:o ORDER BY s.created_at DESC LIMIT 200""",
                    o=owner)
            return [{'id': r[0], 'agent_id': r[1], 'deployment_id': r[2],
                     'version_id': r[3], 'title': r[4], 'state': r[5],
                     'revision': r[6], 'created_at': r[7], 'closed_at': r[8],
                     'application_id': r[9], 'end_user_id': r[10],
                     'version_seq': r[11], 'session_store_id': r[12],
                     'project_id': r[13]}
                    for r in rows]

    def list_application_sessions(self, owner, application_id, end_user_id=None):
        if not self.get_application(owner, application_id):
            raise ProductError('application not found')
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,agent_id,deployment_id,version_id,title,state,revision,
                          created_at,closed_at,application_id,end_user_id
                     FROM agent_sessions
                    WHERE owner_id=:o AND application_id=:a
                      AND (CAST(:eu AS TEXT) IS NULL OR end_user_id=:eu)
                    ORDER BY created_at DESC LIMIT 500""",
                o=owner, a=application_id, eu=end_user_id)
            return [{'id': r[0], 'agent_id': r[1], 'deployment_id': r[2],
                     'version_id': r[3], 'title': r[4], 'state': r[5],
                     'revision': r[6], 'created_at': r[7], 'closed_at': r[8],
                     'application_id': r[9], 'end_user_id': r[10]}
                    for r in rows]

    def expire_idle_sessions(self, limit=100):
        """Close idle Session-mode sessions whose runtime idle window elapsed."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT s.id,s.owner_id,s.deployment_id,
                          (r.runtime_config->'lifecycle'->>'idle_seconds')::int
                     FROM agent_sessions s
                     JOIN agent_deployments d ON d.id=s.deployment_id
                     JOIN agent_service_revisions r
                       ON r.deployment_id=d.id AND r.generation=d.generation
                    WHERE s.state='ACTIVE' AND d.service_mode='session'
                      AND COALESCE((r.runtime_config->'lifecycle'->>'idle_seconds')::int,0)>0
                      AND NOT EXISTS (
                        SELECT 1 FROM agent_turns t WHERE t.session_id=s.id
                          AND t.state IN ('QUEUED','RUNNING','RECOVERING'))
                      AND GREATEST(
                        s.created_at,
                        COALESCE((SELECT max(COALESCE(t.completed_at,t.created_at))
                                    FROM agent_turns t WHERE t.session_id=s.id),
                                 s.created_at))
                          < now() - ((r.runtime_config->'lifecycle'->>'idle_seconds')::int
                                     || ' seconds')::interval
                    LIMIT :n FOR UPDATE OF s""", n=limit)
            for session_id, owner, deployment_id, idle in rows:
                con.run(
                    """UPDATE agent_sessions SET state='CLOSED',closed_at=now()
                        WHERE id=:i AND state='ACTIVE'""", i=session_id)
                con.run(
                    """INSERT INTO audit_events(tenant_id,id,owner_id,actor,action,resource,detail)
                       VALUES(current_setting('app.tenant_id'),:i,:o,'system','session.idle_reclaim',:r,CAST(:d AS jsonb))""",
                    i=_id(), o=owner, r='session:' + session_id,
                    d=json.dumps({'deployment': deployment_id,
                                  'idle_seconds': idle}))
        return len(rows)

    def close_session(self, owner, session_id):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            if con.run("""SELECT 1 FROM agent_turns WHERE session_id=:s AND owner_id=:o
                AND state IN ('QUEUED','RUNNING','RECOVERING') LIMIT 1""", s=session_id, o=owner):
                raise ProductError('还有活动轮次，请先取消或等待完成后关闭会话')
            rows = con.run(
                """UPDATE agent_sessions SET state='CLOSED',closed_at=now()
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE' RETURNING id""",
                i=session_id, o=owner)
            if rows and con.run("SELECT to_regclass('tool_sessions')")[0][0]:
                con.run("""UPDATE tool_sessions SET state='CLOSED'
                            WHERE owner_id=:o AND agent_session_id=:s
                              AND state IN ('ACTIVE','IDLE')""",
                        o=owner, s=session_id)
            return bool(rows)

    def active_turns(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,job_id FROM agent_turns
                    WHERE session_id=:s AND owner_id=:o
                      AND state IN ('QUEUED','RUNNING','RECOVERING') ORDER BY seq""",
                s=session_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'job_id': r[2]} for r in rows]

    # ------------------------------------------------------------- admission
    @staticmethod
    def _admission_policy(con, deployment_id, for_update=False):
        suffix = " FOR UPDATE" if for_update else ""
        rows = con.run(
            """SELECT deployment_id,tenant_id,owner_id,enabled,max_inflight,
                      max_inflight_per_end_user,queue_limit,queue_timeout_seconds,
                      revision
                 FROM service_scaling_policies
                WHERE deployment_id=:d""" + suffix, d=deployment_id)
        if not rows:
            return None
        r = rows[0]
        return {'deployment_id': r[0], 'tenant_id': r[1], 'owner_id': r[2],
                'enabled': bool(r[3]), 'max_inflight': int(r[4]),
                'max_inflight_per_end_user': int(r[5]),
                'queue_limit': int(r[6]), 'queue_timeout_seconds': int(r[7]),
                'revision': int(r[8])}

    def get_admission_policy(self, owner, deployment_id):
        with self.ledger._tx() as con:
            deployment = con.run(
                "SELECT owner_id,state FROM agent_deployments "
                "WHERE id=:d AND owner_id=:o", d=deployment_id, o=owner)
            if not deployment:
                raise ProductError('deployment not found')
            policy = self._admission_policy(con, deployment_id)
        if policy is None:
            policy = {'deployment_id': deployment_id,
                      'tenant_id': _effective_tenant(), 'owner_id': owner,
                      'enabled': False, 'max_inflight': 4,
                      'max_inflight_per_end_user': 1, 'queue_limit': 16,
                      'queue_timeout_seconds': 120, 'revision': 0}
        policy['tenant_max_inflight'] = config.ADMISSION_TENANT_MAX_INFLIGHT
        return policy

    def admission_metrics(self, owner, deployment_id, window_seconds=3600):
        window = max(60, min(int(window_seconds), 86400))
        with self.ledger._tx() as con:
            deployment = con.run(
                "SELECT 1 FROM agent_deployments WHERE id=:d AND owner_id=:o",
                d=deployment_id, o=owner)
            if not deployment:
                raise ProductError('deployment not found')
            counts = {}
            for key, state in (('admitted', 'ADMITTED'), ('waiting', 'WAITING')):
                counts[key] = int(con.run(
                    """SELECT count(*) FROM agent_turns t
                         JOIN agent_sessions s ON s.id=t.session_id
                        WHERE s.deployment_id=:d AND t.state IN
                              ('QUEUED','RUNNING','RECOVERING')
                          AND t.admission_state=:st""",
                    d=deployment_id, st=state)[0][0])
            counts['executing'] = int(con.run(
                """SELECT count(*) FROM ledger_jobs
                    WHERE payload->>'deployment_id'=:d AND state='RUNNING'""",
                d=deployment_id)[0][0])
            counts['release_pending'] = int(con.run(
                """SELECT count(*) FROM ledger_jobs
                    WHERE payload->>'deployment_id'=:d
                      AND release_state IN ('PENDING','FAILED')""",
                d=deployment_id)[0][0])
            wait = con.run(
                """SELECT count(*), percentile_cont(0.5) WITHIN GROUP (
                             ORDER BY extract(epoch FROM (admission_admitted_at-admission_queued_at))),
                          percentile_cont(0.95) WITHIN GROUP (
                             ORDER BY extract(epoch FROM (admission_admitted_at-admission_queued_at)))
                     FROM agent_turns t
                     JOIN agent_sessions s ON s.id=t.session_id
                    WHERE s.deployment_id=:d AND t.admission_queued_at IS NOT NULL
                      AND t.admission_admitted_at IS NOT NULL
                      AND t.admission_admitted_at > now()-make_interval(secs => :w)""",
                d=deployment_id, w=window)[0]
            startup = con.run(
                """WITH pairs AS (
                     SELECT e.job_id,
                            min(e.created_at) FILTER (WHERE e.stage='runtime_create_started') AS started,
                            min(e.created_at) FILTER (WHERE e.stage='runtime_created') AS created
                       FROM agent_execution_events e
                       JOIN ledger_jobs j ON j.id=e.job_id
                      WHERE j.payload->>'deployment_id'=:d
                        AND e.created_at > now()-make_interval(secs => :w)
                      GROUP BY e.job_id)
                   SELECT count(*), percentile_cont(0.5) WITHIN GROUP (
                              ORDER BY extract(epoch FROM (created-started))),
                          percentile_cont(0.95) WITHIN GROUP (
                              ORDER BY extract(epoch FROM (created-started)))
                     FROM pairs WHERE started IS NOT NULL AND created IS NOT NULL""",
                d=deployment_id, w=window)[0]
            pool = con.run(
                """SELECT count(*), count(*) FILTER (WHERE (e.detail->>'pool_hit')::boolean)
                     FROM agent_execution_events e
                     JOIN ledger_jobs j ON j.id=e.job_id
                    WHERE j.payload->>'deployment_id'=:d
                      AND e.stage='runtime_created'
                      AND e.created_at > now()-make_interval(secs => :w)""",
                d=deployment_id, w=window)[0]
            open_sessions = int(con.run(
                """SELECT count(*) FROM agent_sessions
                    WHERE deployment_id=:d AND state='ACTIVE'""",
                d=deployment_id)[0][0])
            active_sessions = int(con.run(
                """SELECT count(DISTINCT t.session_id) FROM agent_turns t
                     JOIN agent_sessions s ON s.id=t.session_id
                    WHERE s.deployment_id=:d
                      AND t.created_at > now()-make_interval(secs => 900)""",
                d=deployment_id)[0][0])
        return {
            'deployment_id': deployment_id,
            'window_seconds': window,
            'counts': counts,
            'admission_wait': {
                'window_seconds': window, 'samples': int(wait[0] or 0),
                'p50_ms': (int(float(wait[1]) * 1000)
                           if wait[1] is not None else None),
                'p95_ms': (int(float(wait[2]) * 1000)
                           if wait[2] is not None else None)},
            'runtime_startup': {
                'window_seconds': window, 'samples': int(startup[0] or 0),
                'p50_ms': (int(float(startup[1]) * 1000)
                           if startup[1] is not None else None),
                'p95_ms': (int(float(startup[2]) * 1000)
                           if startup[2] is not None else None),
                'definition': 'runtime_created - runtime_create_started'},
            'pool_hit': {
                'window_seconds': window, 'samples': int(pool[0] or 0),
                'hits': int(pool[1] or 0),
                'rate': (float(pool[1]) / float(pool[0])
                         if pool[0] else None)},
            'sessions': {'open': open_sessions,
                         'active_window_seconds': 900,
                         'active': active_sessions},
        }

    def set_admission_policy(self, owner, deployment_id, expected_revision, **values):
        allowed = ('enabled', 'max_inflight', 'max_inflight_per_end_user',
                   'queue_limit', 'queue_timeout_seconds')
        clean = {k: values[k] for k in allowed if values.get(k) is not None}
        if 'enabled' in clean:
            if type(clean['enabled']) is not bool:
                raise ProductError('enabled must be boolean')
        for key, low, high in (('max_inflight', 1, 10000),
                               ('max_inflight_per_end_user', 1, 10000),
                               ('queue_limit', 0, 100000),
                               ('queue_timeout_seconds', 1, 86400)):
            if key in clean:
                if type(clean[key]) is not int or not low <= clean[key] <= high:
                    raise ProductError('%s out of range' % key)
        with self.ledger._tx() as con:
            deployment = con.run(
                "SELECT owner_id FROM agent_deployments "
                "WHERE id=:d AND owner_id=:o FOR UPDATE",
                d=deployment_id, o=owner)
            if not deployment:
                raise ProductError('deployment not found')
            current = self._admission_policy(con, deployment_id, for_update=True)
            revision = current['revision'] if current else 0
            if int(expected_revision) != revision:
                raise ProductError('admission policy revision conflict')
            merged = dict(current or {
                'enabled': False, 'max_inflight': 4,
                'max_inflight_per_end_user': 1, 'queue_limit': 16,
                'queue_timeout_seconds': 120})
            merged.update(clean)
            if merged['max_inflight_per_end_user'] > merged['max_inflight']:
                raise ProductError('per-end-user limit exceeds service limit')
            if current is None:
                con.run("""INSERT INTO service_scaling_policies(
                               deployment_id,tenant_id,owner_id,enabled,
                               max_inflight,max_inflight_per_end_user,
                               queue_limit,queue_timeout_seconds,revision,
                               updated_by)
                           VALUES(:d,:t,:o,:e,:m,:u,:q,:qt,1,:by)""",
                        d=deployment_id, t=_effective_tenant(), o=owner,
                        e=merged['enabled'], m=merged['max_inflight'],
                        u=merged['max_inflight_per_end_user'],
                        q=merged['queue_limit'], qt=merged['queue_timeout_seconds'],
                        by=owner)
            else:
                con.run("""UPDATE service_scaling_policies SET
                               enabled=:e,max_inflight=:m,
                               max_inflight_per_end_user=:u,
                               queue_limit=:q,queue_timeout_seconds=:qt,
                               revision=revision+1,updated_by=:by,
                               updated_at=now()
                            WHERE deployment_id=:d""",
                        e=merged['enabled'], m=merged['max_inflight'],
                        u=merged['max_inflight_per_end_user'],
                        q=merged['queue_limit'], qt=merged['queue_timeout_seconds'],
                        by=owner, d=deployment_id)
        return self.get_admission_policy(owner, deployment_id)

    def _admission_decision(self, con, owner, deployment_id,
                            application_id, end_user_id):
        if not config.SERVICE_ADMISSION:
            return 'NONE', None
        policy = self._admission_policy(con, deployment_id)
        if not policy or not policy['enabled']:
            return 'NONE', None
        con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                k='admission:' + str(deployment_id))
        con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                k='admission-tenant:' + str(_effective_tenant()))
        admitted = con.run(
            """SELECT count(*) FROM agent_turns t
                 JOIN agent_sessions s ON s.id=t.session_id
                WHERE s.deployment_id=:d AND t.state IN
                      ('QUEUED','RUNNING','RECOVERING')
                  AND t.admission_state='ADMITTED'""", d=deployment_id)[0][0]
        tenant = con.run(
            """SELECT count(*) FROM agent_turns
                WHERE state IN ('QUEUED','RUNNING','RECOVERING')
                  AND admission_state='ADMITTED'
                  AND tenant_id=:t""", t=_effective_tenant())[0][0]
        if application_id and end_user_id:
            scope = con.run(
                """SELECT count(*) FROM agent_turns
                    WHERE owner_id=:o AND application_id=:a AND end_user_id=:u
                      AND state IN ('QUEUED','RUNNING','RECOVERING')
                      AND admission_state='ADMITTED'""",
                o=owner, a=application_id, u=end_user_id)[0][0]
        else:
            scope = con.run(
                """SELECT count(*) FROM agent_turns
                    WHERE owner_id=:o AND application_id IS NULL
                      AND end_user_id IS NULL
                      AND state IN ('QUEUED','RUNNING','RECOVERING')
                      AND admission_state='ADMITTED'""", o=owner)[0][0]
        from . import tenant_scheduler
        tenant_limit = tenant_scheduler.effective_limit_con(
            con, _effective_tenant())
        fits = (int(admitted) < policy['max_inflight']
                and int(tenant) < tenant_limit
                and int(scope) < policy['max_inflight_per_end_user'])
        if fits:
            return 'ADMITTED', None
        queued = con.run(
            """SELECT count(*) FROM agent_turns t
                 JOIN agent_sessions s ON s.id=t.session_id
                WHERE s.deployment_id=:d AND t.state='QUEUED'
                  AND t.admission_state='WAITING'""", d=deployment_id)[0][0]
        if int(queued) >= policy['queue_limit']:
            raise AdmissionRejected(
                'admission queue is full', 'ADMISSION_QUEUE_FULL',
                retry_after=policy['queue_timeout_seconds'])
        return 'WAITING', policy['queue_timeout_seconds']

    def promote_waiting(self, limit=10, force=False):
        """Promote waiting turns that now fit; ``force`` drains on flag-off."""
        promoted = []
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.session_id,t.owner_id,t.application_id,
                          t.end_user_id,s.deployment_id,s.agent_id,s.version_id
                     FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                    WHERE t.state='QUEUED' AND t.admission_state='WAITING'
                    ORDER BY t.admission_queued_at NULLS FIRST
                    FOR UPDATE OF t SKIP LOCKED LIMIT :n""",
                n=max(1, min(int(limit), 100)))
            for row in rows:
                if not force:
                    state, _timeout = self._admission_decision(
                        con, row[2], row[5], row[3], row[4])
                    if state != 'ADMITTED':
                        continue
                con.run("""UPDATE agent_turns
                              SET admission_state='ADMITTED',
                                  admission_deadline=NULL,
                                  admission_admitted_at=now()
                            WHERE id=:i AND admission_state='WAITING'""",
                        i=row[0])
                promoted.append({'turn_id': row[0], 'session_id': row[1],
                                 'owner_id': row[2], 'deployment_id': row[5],
                                 'agent_id': row[6], 'version_id': row[7]})
        return promoted

    def expire_waiting(self, limit=100):
        expired = []
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id FROM agent_turns
                    WHERE state='QUEUED' AND admission_state='WAITING'
                      AND admission_deadline IS NOT NULL
                      AND admission_deadline < now()
                    ORDER BY admission_deadline FOR UPDATE SKIP LOCKED
                    LIMIT :n""", n=max(1, min(int(limit), 500)))
            for (turn_id,) in rows:
                if self.finish_turn_in_transaction(
                        con, turn_id, 'FAILED',
                        error='ADMISSION_QUEUE_TIMEOUT'):
                    con.run("""UPDATE agent_turns SET admission_state='EXPIRED'
                                WHERE id=:i""", i=turn_id)
                    expired.append(turn_id)
        return expired

    # ---------------------------------------------------------------- turns
    def create_turn(self, owner, session_id, input_text, resume_of=None,
                    resume_checkpoint=None):
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            parent = con.run('''SELECT s.agent_id,s.deployment_id,s.application_id,d.state,s.worker_workspace
                FROM agent_sessions s JOIN agent_deployments d ON d.id=s.deployment_id
                WHERE s.id=:i AND s.owner_id=:o''', i=session_id, o=owner)
            if not parent or parent[0][3] not in ('ACTIVE', 'DEBUG'):
                raise ProductError('服务已下线，不能继续提交轮次')
            require_active(con, owner, 'agents', parent[0][0])
            if parent[0][2]:
                require_active(con, owner, 'applications', parent[0][2])
            rows = con.run(
                """SELECT state,application_id,end_user_id FROM agent_sessions
                    WHERE id=:i AND owner_id=:o""",
                i=session_id, o=owner)
            if not rows or rows[0][0] != 'ACTIVE':
                raise ProductError('session is not active')
            app, eu = rows[0][1], rows[0][2]
            con.run("SELECT pg_advisory_xact_lock(hashtext(:s))", s=session_id)
            if resume_of is not None:
                source = con.run(
                    """SELECT state FROM agent_turns
                        WHERE id=:i AND session_id=:s AND owner_id=:o FOR UPDATE""",
                    i=resume_of, s=session_id, o=owner)
                if not source or source[0][0] not in ('FAILED', 'PAUSED'):
                    raise ProductError('turn is no longer resumable')
                if con.run("SELECT 1 FROM agent_turns WHERE resume_of=:i", i=resume_of):
                    raise ProductError('turn has already been resumed')
            if parent[0][4] and resume_of is None and con.run(
                    "SELECT 1 FROM agent_turns WHERE session_id=:s LIMIT 1", s=session_id):
                raise ProductError('worker workspace already has a task')
            active = con.run(
                """SELECT 1 FROM agent_turns WHERE session_id=:s
                    AND (state IN ('QUEUED','RUNNING','RECOVERING')
                         OR (state='PAUSED' AND id IS DISTINCT FROM CAST(:source AS TEXT)
                             AND NOT EXISTS (SELECT 1 FROM agent_turns r
                                              WHERE r.resume_of=agent_turns.id)))
                    LIMIT 1""", s=session_id, source=resume_of)
            if active:
                raise ProductError('session already has an active turn')
            rows = con.run("SELECT COALESCE(MAX(seq),0)+1 FROM agent_turns WHERE session_id=:s", s=session_id)
            if not self.check_quota(owner, 'turns_per_session',
                                    session_id=session_id, connection=con):
                raise ProductError('turn quota exceeded')
            seq = rows[0][0]
            tid = _id()
            admission_state, wait_seconds = self._admission_decision(
                con, owner, parent[0][1], app, eu)
            con.run(
                """INSERT INTO agent_turns(tenant_id,id,session_id,owner_id,application_id,
                       end_user_id,seq,input_text,state,resume_of,resume_checkpoint,
                       admission_state,admission_queued_at,admission_deadline,
                       admission_admitted_at)
                   VALUES(current_setting('app.tenant_id'),:i,:s,:o,:app,:eu,:n,:x,'QUEUED',:ro,
                          (:rc)::jsonb,:ad,
                          CASE WHEN :ad='WAITING' THEN now() END,
                          CASE WHEN :ad='WAITING' THEN
                               now()+make_interval(secs => :wait) END,
                          CASE WHEN :ad='ADMITTED' THEN now() END)""",
                i=tid, s=session_id, o=owner, app=app, eu=eu, n=seq,
                x=input_text, ro=resume_of,
                rc=(json.dumps(resume_checkpoint, ensure_ascii=False)
                    if resume_checkpoint is not None else None),
                ad=admission_state, wait=int(wait_seconds or 0))
            return {'id': tid, 'seq': seq, 'state': 'QUEUED',
                    'resume_of': resume_of,
                    'admission_state': admission_state,
                    'admission_deadline': (time.time() + wait_seconds
                                           if wait_seconds else None)}

    def resume_turn(self, owner, turn_id):
        """Create a new turn that continues a paused or failed turn's safe checkpoint.

        Only a safe checkpoint (tool results applied) qualifies, and every child
        tool job must be terminal with its runtime released; otherwise the
        outcome is unknown and resume is refused.
        """
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.session_id,t.input_text,t.state,t.job_id,
                          t.checkpoint,t.checkpoint_seq,t.checkpoint_safe
                     FROM agent_turns t
                    WHERE t.id=:i AND t.owner_id=:o""", i=turn_id, o=owner)
            if not rows:
                raise ProductError("turn not found")
            (old_id, session_id, input_text, state, job_id,
             checkpoint, seq, safe) = rows[0]
            if state not in ("FAILED", "PAUSED"):
                raise ProductError("only a failed or paused turn can resume")
            if not safe or not seq or not isinstance(checkpoint, dict) or not checkpoint:
                raise ProductError("turn has no safe checkpoint")
            if job_id:
                old_job = con.run(
                    """SELECT j.state,j.release_state,j.runtime_ref,
                              b.exhausted IS NOT NULL OR b.deadline_at<=clock_timestamp()
                              OR b.model_used>=b.model_limit
                         FROM ledger_jobs j
                         LEFT JOIN loop_budgets b ON b.job_id=j.id
                        WHERE j.id=:j AND j.tenant=:o""", j=job_id, o=owner)
                if not old_job:
                    raise ProductError("turn job not found")
                job_state, release, ref, exhausted = old_job[0]
                if exhausted:
                    raise ProductError("Loop budget exhausted; resume refused")
                if job_state not in ("SUCCEEDED", "FAILED", "CANCELLED"):
                    raise ProductError("turn job is still active")
                if ref and release != "RELEASED":
                    raise ProductError("old runtime is not released; resume refused")
                pending = con.run(
                    """SELECT 1 FROM ledger_jobs j
                        LEFT JOIN ledger_effects e
                          ON e.job_id=j.id AND e.effect_key='run'
                        WHERE j.tenant=:o AND j.payload->>'parent_job_id'=:j
                          AND j.kind IN ('code_tool','browser_tool')
                          AND (j.state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                               OR j.release_state NOT IN ('NONE','RELEASED')
                               OR (j.runtime_ref IS NOT NULL AND j.release_state<>'RELEASED')
                               OR e.state IN ('PENDING','UNKNOWN'))
                        LIMIT 1""", o=owner, j=job_id)
                if pending:
                    raise ProductError(
                        "a child tool has unresolved effects; resume refused")
        new = self.create_turn(owner, session_id, input_text,
                               resume_of=old_id, resume_checkpoint=checkpoint)
        return {**new, "resumed_from": old_id}

    def attach_turn_job(self, turn_id, job_id):
        with self.ledger._tx() as con:
            con.run("UPDATE agent_turns SET job_id=:j WHERE id=:i", j=job_id, i=turn_id)

    def _converge_approval_stop(self, con, owner, parent_job, decision):
        """Persist the stop obligation in the approval transaction.

        The waiting request is not the source of truth: a rejected or expired
        approval must fail the turn and cancel the job even if that request
        disconnects or its later best-effort calls fail.
        """
        # Keep the ledger lock order used by cancel_endpoint_turn: job first,
        # then the product turn. This avoids a job/turn lock inversion.
        job = con.run(
            "SELECT id FROM ledger_jobs WHERE id=:j FOR UPDATE",
            j=parent_job)
        if not job:
            return False
        rows = con.run(
            """SELECT id,state FROM agent_turns
                WHERE job_id=:j AND owner_id=:o FOR UPDATE""",
            j=parent_job, o=owner)
        if not rows or rows[0][1] in TERMINAL:
            return False
        self.ledger.cancel_job(parent_job, tenant=owner, connection=con)
        reason = ("tool denied by policy" if str(decision).upper() == "DENIED"
                  else "tool approval " + str(decision).lower())
        self.finish_turn_in_transaction(
            con, rows[0][0], "FAILED", error=reason)
        con.run("""UPDATE agent_executions SET state='FAILED',updated_at=now()
                    WHERE job_id=:j AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')""",
                j=parent_job)
        return True

    def fail_turn_for_approval(self, owner, turn_id, parent_job, decision):
        with self.ledger._tx() as con:
            return self._converge_approval_stop(con, owner, parent_job, decision)

    def create_tool_approval(self, owner, parent_job, kind, payload,
                             decision_id=None, policy_version=None,
                             reason=None, layer=None,
                             authorization_context=None,
                             policy_set_id=None, policy_set_version=None,
                             policy_set_name=None, binding_target_kind=None,
                             binding_target_id=None, binding_target_detail=None):
        """Idempotent per (turn, kind, payload) so a retried tool call reuses it.

        Bind approval to the call and policy context, but not the random audit
        decision ID: retries of the same authorization reuse a live approval.
        """
        body = dict(payload or {})
        if decision_id or policy_version is not None or reason or layer:
            body["_policy"] = {"decision_id": decision_id,
                               "version": policy_version,
                               "reason": reason, "layer": layer}
        if policy_set_id:
            body.setdefault("_policy", {}).update({
                "policy_set_id": policy_set_id,
                "policy_set_version": policy_set_version,
                "policy_set_name": policy_set_name,
                "binding_target_kind": binding_target_kind,
                "binding_target_id": binding_target_id,
                "binding_target_detail": binding_target_detail})
        if authorization_context is not None:
            body.setdefault("_policy", {})["context_sha"] = hashlib.sha256(
                json.dumps(authorization_context, sort_keys=True,
                           ensure_ascii=False, default=str).encode()).hexdigest()
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False)
        binding = dict(body)
        if "_policy" in binding:
            binding["_policy"] = dict(binding["_policy"])
            binding["_policy"].pop("decision_id", None)
        digest = hashlib.sha256(json.dumps(
            {"kind": kind, "payload": binding}, sort_keys=True,
            ensure_ascii=False).encode()).hexdigest()
        with self.ledger._tx() as con:
            con.run("""SELECT pg_advisory_xact_lock(
                           hashtext(current_setting('app.tenant_id')),
                           hashtext(:k))""",
                    k="tool-approval:" + str(owner) + ":" + str(parent_job)
                      + ":" + digest)
            rows = con.run(
                """SELECT id,state FROM tool_approvals
                    WHERE owner_id=:o AND parent_job_id=:j AND payload_sha=:h
                      AND state IN ('PENDING','APPROVED')
                      AND created_at > now()-make_interval(secs => :ttl)
                    ORDER BY created_at DESC LIMIT 1""",
                o=owner, j=parent_job, h=digest,
                ttl=config.APPROVAL_TTL_SECONDS)
            if rows:
                return {"id": rows[0][0], "state": rows[0][1]}
            approval_id = _id()
            con.run(
                """INSERT INTO tool_approvals(tenant_id,id,owner_id,parent_job_id,kind,
                       payload,payload_sha)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:j,:k,(:p)::jsonb,:h)""",
                i=approval_id, o=owner, j=parent_job, k=kind,
                p=raw, h=digest)
        return {"id": approval_id, "state": "PENDING"}

    def decide_tool_approval(self, owner, approval_id, action, actor):
        if action not in ("approve", "reject"):
            raise ProductError("action must be approve or reject")
        state = "APPROVED" if action == "approve" else "REJECTED"
        expired = False
        with self.ledger._tx() as con:
            loop_row = con.run(
                """SELECT parent_job_id FROM tool_approvals
                     WHERE id=:i AND owner_id=:o AND kind='loop'""",
                i=approval_id, o=owner)
            if loop_row:
                from .loop_policy import decide
                result = decide(self, con, approval_id, owner, action, actor,
                                loop_row[0][0])
                expired = result["state"] == "EXPIRED"
            else:
                result = None
            if result is None:
                rows = con.run(
                    """SELECT state,kind,parent_job_id,
                              created_at <= now()-make_interval(secs => :ttl) AS stale
                         FROM tool_approvals
                        WHERE id=:i AND owner_id=:o FOR UPDATE""",
                    i=approval_id, o=owner, ttl=config.APPROVAL_TTL_SECONDS)
                if not rows:
                    raise ProductError("approval not found")
                current, kind, parent_job, stale = rows[0]
                if current != "PENDING":
                    raise ProductError("approval already decided")
                if stale:
                    con.run("""UPDATE tool_approvals SET state='EXPIRED',
                                   decided_at=now()
                                WHERE id=:i AND owner_id=:o AND state='PENDING'""",
                            i=approval_id, o=owner)
                    expired = True
                else:
                    changed = con.run(
                        """UPDATE tool_approvals SET state=:s,decided_by=:a,
                               decided_at=now()
                            WHERE id=:i AND owner_id=:o AND state='PENDING'
                            RETURNING state""",
                        s=state, a=actor, i=approval_id, o=owner)
                    if not changed:
                        raise ProductError("approval already decided")
                if state == "REJECTED" or expired:
                    self._converge_approval_stop(
                        con, owner, parent_job, "EXPIRED" if expired else state)
        if expired:
            raise ProductError("approval expired")
        return result or {"id": approval_id, "state": state, "kind": kind}

    def await_tool_approval(self, owner, approval_id, timeout=None):
        timeout = config.APPROVAL_TIMEOUT_SECONDS if timeout is None else timeout
        stale_seconds = config.APPROVAL_TTL_SECONDS
        deadline = time.monotonic() + max(1, int(timeout))
        while time.monotonic() < deadline:
            with self.ledger._tx() as con:
                rows = con.run(
                    """SELECT state,
                              created_at < now()-make_interval(secs => :ttl),
                              parent_job_id
                         FROM tool_approvals WHERE id=:i AND owner_id=:o""",
                    i=approval_id, o=owner, ttl=stale_seconds)
                if not rows:
                    raise ProductError("approval not found")
                state, stale, parent_job = rows[0]
                if state in ("APPROVED", "REJECTED", "EXPIRED"):
                    return state
                if stale:
                    changed = con.run(
                        """UPDATE tool_approvals SET state='EXPIRED',
                               decided_at=now()
                            WHERE id=:i AND owner_id=:o AND state='PENDING'
                            RETURNING state""", i=approval_id, o=owner)
                    if changed:
                        self._converge_approval_stop(
                            con, owner, parent_job, "EXPIRED")
                        return "EXPIRED"
                    # A concurrent decision won the transition; report it.
                    current = con.run(
                        "SELECT state FROM tool_approvals WHERE id=:i AND owner_id=:o",
                        i=approval_id, o=owner)
                    if not current:
                        raise ProductError("approval not found")
                    return current[0][0]
            time.sleep(0.5)
        with self.ledger._tx() as con:
            changed = con.run(
                """UPDATE tool_approvals SET state='EXPIRED',
                       decided_at=now()
                    WHERE id=:i AND owner_id=:o AND state='PENDING'
                    RETURNING state,parent_job_id""", i=approval_id, o=owner)
            if changed:
                self._converge_approval_stop(
                    con, owner, changed[0][1], "EXPIRED")
                return "EXPIRED"
            current = con.run(
                "SELECT state FROM tool_approvals WHERE id=:i AND owner_id=:o",
                i=approval_id, o=owner)
        if not current:
            raise ProductError("approval not found")
        return current[0][0]

    def notify_approval(self, owner, approval_id, kind, parent_job):
        """Best-effort webhook for pending approvals; never sends tool content."""
        body = {"approval_id": approval_id, "kind": kind,
                "turn_job": parent_job, "owner": owner}
        delivered = self.notify_event(owner, 'approval', body) > 0
        url = config.APPROVAL_WEBHOOK
        if url:
            delivered = self._notification_post(url, '', body) or delivered
        return delivered

    def list_tool_approvals(self, owner, state="PENDING", limit=50, session_id=None):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,kind,parent_job_id,payload,state,created_at,decided_at
                     FROM tool_approvals
                    WHERE owner_id=:o AND state=:s
                      AND (CAST(:session AS TEXT) IS NULL OR EXISTS (
                          SELECT 1 FROM agent_turns t
                           WHERE t.job_id=tool_approvals.parent_job_id
                             AND t.tenant_id=tool_approvals.tenant_id
                             AND t.owner_id=:o AND t.session_id=:session))
                    ORDER BY created_at DESC LIMIT :n""",
                o=owner, s=state, session=session_id, n=min(int(limit), 200))
            return [{"id": r[0], "kind": r[1], "parent_job_id": r[2],
                     "payload": (json.loads(r[3]) if isinstance(r[3], str) else r[3]),
                     "state": r[4], "created_at": r[5],
                     "decided_at": r[6]} for r in rows]

    def list_tool_effects(self, owner, turn_id):
        """Child tool jobs and their durable effect state for one turn."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT j.id,j.kind,j.state,j.release_state,e.state,e.fence_token
                     FROM agent_turns t
                     JOIN ledger_jobs j ON j.payload->>'parent_job_id'=t.job_id
                     LEFT JOIN ledger_effects e
                       ON e.job_id=j.id AND e.effect_key='run'
                    WHERE t.id=:t AND t.owner_id=:o
                      AND j.kind IN ('code_tool','browser_tool')
                    ORDER BY j.created_at DESC""", t=turn_id, o=owner)
            return [{"job_id": r[0], "kind": r[1], "state": r[2],
                     "release_state": r[3], "effect_state": r[4],
                     "fence_token": r[5]}
                    for r in rows if r[4] == "UNKNOWN"]

    def resolve_tool_effect(self, owner, turn_id, job_id, decision, actor):
        """Owner attestation for an UNKNOWN tool effect, with audit."""
        if decision not in ("applied", "not_applied"):
            raise ProductError("decision must be applied or not_applied")
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT j.id,j.kind FROM agent_turns t
                     JOIN ledger_jobs j ON j.payload->>'parent_job_id'=t.job_id
                    WHERE t.id=:t AND t.owner_id=:o AND j.id=:j
                      AND j.kind IN ('code_tool','browser_tool')""",
                t=turn_id, o=owner, j=job_id)
            if not rows:
                raise ProductError("tool job not found for this turn")
            effect = con.run(
                """SELECT state,fence_token FROM ledger_effects
                    WHERE job_id=:j AND effect_key='run'""", j=job_id)
            if not effect or effect[0][0] != "UNKNOWN":
                raise ProductError("tool effect is not UNKNOWN")
            fence = effect[0][1]
        from provider.task_ledger import LedgerError
        try:
            state = self.ledger.resolve_unknown_effect(
                job_id, "run", fence, observed=(decision == "applied"))
        except LedgerError as exc:
            raise ProductError(str(exc))
        return {"job_id": job_id, "effect_state": state,
                "decision": decision, "actor": actor}

    def turn_resume_checkpoint(self, turn_id):
        with self.ledger._tx() as con:
            rows = con.run(
                "SELECT resume_checkpoint FROM agent_turns WHERE id=:i",
                i=turn_id)
        return rows[0][0] if rows else None

    def deployment_worker_jobs(self, owner, deployment_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.seq,t.input_text,t.state,t.job_id,t.created_at,
                          t.error
                     FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                    WHERE s.deployment_id=:d AND s.owner_id=:o
                    ORDER BY t.created_at DESC LIMIT 200""",
                d=deployment_id, o=owner)
        return [{'id': r[0], 'seq': r[1], 'input': r[2], 'state': r[3],
                 'job_id': r[4], 'created_at': r[5], 'error': r[6]}
                for r in rows]

    def active_runtime_instances(self, owner, deployment_id, limit=50):
        """Running/queued/releasing ledger jobs for one Agent Runtime."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT j.id,j.kind,j.state,j.runtime_kind,j.runtime_ref,
                          COALESCE(j.runtime_state,''),COALESCE(j.release_state,''),
                          j.created_at,j.updated_at,
                          j.payload->>'turn_id',j.payload->>'session_id',
                          s.title
                     FROM ledger_jobs j
                     LEFT JOIN agent_sessions s
                       ON s.id=j.payload->>'session_id' AND s.owner_id=:o
                    WHERE j.tenant=:o AND (
                          j.state IN ('QUEUED','CLAIMED','RUNNING','RECOVERING')
                       OR (COALESCE(j.runtime_ref,'') <> ''
                           AND COALESCE(j.runtime_state,'none') NOT IN ('none','released'))
                       OR j.release_state IN ('PENDING','FAILED'))
                      AND (j.payload->>'deployment_id'=:d
                           OR j.payload->>'session_id' IN (
                              SELECT id FROM agent_sessions
                               WHERE deployment_id=:d AND owner_id=:o))
                    ORDER BY j.created_at DESC LIMIT :l""",
                o=owner, d=deployment_id, l=max(1, min(int(limit), 200)))
        def iso(v):
            return v.isoformat() if hasattr(v, 'isoformat') else v
        return [{
            'id': r[0], 'kind': r[1], 'state': r[2], 'runtime_kind': r[3],
            'runtime_ref': r[4], 'runtime_state': r[5], 'release_state': r[6],
            'created_at': iso(r[7]), 'updated_at': iso(r[8]),
            'turn_id': r[9], 'session_id': r[10], 'session_title': r[11],
        } for r in rows]

    def list_turns(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,seq,input_text,state,assistant_message,result,checkpoint,
                          error,created_at,completed_at,checkpoint_seq,
                          checkpoint_safe,resume_of,admission_state,
                          admission_deadline,pause_requested
                     FROM agent_turns
                    WHERE session_id=:s AND owner_id=:o ORDER BY seq""",
                s=session_id, o=owner)
            return [{'id': r[0], 'seq': r[1], 'input': r[2], 'state': r[3],
                     'assistant_message': r[4], 'result': r[5], 'checkpoint': r[6],
                     'error': r[7], 'created_at': r[8], 'completed_at': r[9],
                     'checkpoint_seq': r[10], 'checkpoint_safe': r[11],
                     'resume_of': r[12], 'admission_state': r[13],
                     'admission_deadline': r[14], 'pause_requested': r[15]}
                    for r in rows]

    def get_turn(self, turn_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,session_id,owner_id,seq,input_text,state,job_id,
                          assistant_message,result,checkpoint,error,
                          application_id,end_user_id,resume_of,admission_state,loop_approval_id
                     FROM agent_turns WHERE id=:i AND tenant_id=:t""",
                i=turn_id, t=_effective_tenant())
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'session_id': r[1], 'owner_id': r[2], 'seq': r[3],
                    'input': r[4], 'state': r[5], 'job_id': r[6],
                    'assistant_message': r[7], 'result': r[8],
                    'checkpoint': r[9], 'error': r[10],
                    'application_id': r[11], 'end_user_id': r[12],
                    'resume_of': r[13], 'admission_state': r[14],
                    'loop_approval_id': r[15]}

    def finish_turn(self, turn_id, state, assistant_message=None, result=None,
                    checkpoint=None, error=None, *, expected_fence=None):
        """Close a turn once.  Late worker/reconciler writes cannot overwrite a
        terminal state (for example a user cancellation)."""
        with self.ledger._tx() as con:
            if expected_fence is not None:
                jobs = con.run(
                    """SELECT j.state,j.fence_token FROM ledger_jobs j
                         JOIN agent_turns t ON t.job_id=j.id
                        WHERE t.id=:t FOR UPDATE OF j""", t=turn_id)
                if not jobs or jobs[0][0] in TERMINAL:
                    return False
                if str(jobs[0][1]) != str(expected_fence):
                    raise StaleFence("job fence has changed")
            closed = self.finish_turn_in_transaction(
                con, turn_id, state, assistant_message, result, checkpoint, error)
        if closed and state == "FAILED":
            try:
                with self.ledger._tx() as con:
                    rows = con.run(
                        """SELECT t.owner_id,s.agent_id,t.session_id
                             FROM agent_turns t
                             JOIN agent_sessions s ON s.id=t.session_id
                            WHERE t.id=:i""", i=turn_id)
                if rows:
                    self.notify_event(rows[0][0], 'turn_failed', {
                        'turn_id': turn_id, 'agent_id': rows[0][1],
                        'session_id': rows[0][2],
                        'error': str(error or '')[:300]})
            except Exception:
                log.warning("turn failure notification failed for %s", turn_id, exc_info=True)
        return closed

    @staticmethod
    def finish_turn_in_transaction(con, turn_id, state, assistant_message=None,
                                   result=None, checkpoint=None, error=None):
        rows = con.run(
            """UPDATE agent_turns SET state=:st,assistant_message=:m,
                       result=(:r)::jsonb,
                       checkpoint=CASE WHEN (:c)::jsonb IS NULL
                                       THEN checkpoint ELSE (:c)::jsonb END,
                       error=:e,completed_at=now()
                    WHERE id=:i AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                      AND (state<>'PAUSED' OR :st='CANCELLED')
                   RETURNING session_id""",
            i=turn_id, st=state, m=assistant_message,
            r=json.dumps(result or {}), c=json.dumps(checkpoint) if checkpoint is not None else None,
            e=error)
        if not rows:
            return False
        con.run("""UPDATE loop_budgets SET finished_at=clock_timestamp(),
                            exhausted=CASE WHEN exhausted IS NULL AND :state='FAILED'
                                   AND deadline_at<=clock_timestamp() THEN 'runtime' ELSE exhausted END
                    WHERE finished_at IS NULL AND job_id=(
                        SELECT job_id FROM agent_turns WHERE id=:t)""", t=turn_id, state=state)
        if state == "CANCELLED":
            con.run("""UPDATE tool_approvals SET state='CANCELLED',decided_at=now()
                        WHERE state='PENDING' AND kind='loop' AND id=(
                            SELECT loop_approval_id FROM agent_turns WHERE id=:t)""",
                    t=turn_id)
        con.run("UPDATE agent_sessions SET revision=revision+1 WHERE id=:s",
                s=rows[0][0])
        return True

    def cancel_endpoint_turn(self, owner, session_id, turn_id):
        from . import loop_budget

        with self.ledger._tx() as con:
            job = con.run(
                """SELECT j.id FROM ledger_jobs j JOIN agent_turns t ON t.job_id=j.id
                    WHERE t.id=:t AND t.session_id=:s AND t.owner_id=:o
                      AND j.tenant=:o FOR UPDATE OF j""", t=turn_id, s=session_id, o=owner)
            if not job:
                raise ProductError("turn not found")
            turn = con.run(
                "SELECT state FROM agent_turns WHERE id=:t FOR UPDATE", t=turn_id)[0][0]
            if turn in TERMINAL:
                return False
            job_id = job[0][0]
            if turn == "PAUSED":
                if con.run("SELECT 1 FROM agent_turns WHERE resume_of=:i", i=turn_id):
                    return False
            elif not self.ledger.cancel_job(job_id, tenant=owner, connection=con):
                return False
            loop_budget.cancel_children(self.ledger, con, job_id, owner)
            self.finish_turn_in_transaction(con, turn_id, "CANCELLED", error="cancelled by end user")
            con.run("UPDATE agent_executions SET state='CANCELLED',updated_at=now() WHERE job_id=:j",
                    j=job_id)
            return True

    def request_turn_pause(self, owner, turn_id):
        with self.ledger._tx() as con:
            changed = con.run(
                """UPDATE agent_turns t SET pause_requested=TRUE
                      FROM agent_sessions s JOIN agent_versions v ON v.id=s.version_id
                     WHERE t.id=:i AND t.owner_id=:o AND t.session_id=s.id
                       AND t.state IN ('RUNNING','RECOVERING') AND v.mode='configured'
                     RETURNING t.id""", i=turn_id, o=owner)
            if not changed:
                raise ProductError("only a running configured Loop can be paused")

    def save_turn_checkpoint(self, job_id, checkpoint, seq, safe, *, fence=None):
        """Persist a monotonic mid-turn safe point; only the active turn wins.

        The sequence number is authoritative: a late or replayed request cannot
        rewind a newer checkpoint. Content is bounded to keep the row small.
        """
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        raw = json.dumps(checkpoint, ensure_ascii=False)
        if len(raw.encode()) > 32768:
            raise ProductError("checkpoint exceeds 32 KiB")
        seq = int(seq)
        if seq < 1:
            raise ProductError("checkpoint sequence must be positive")
        with self.ledger._tx() as con:
            jobs = con.run(
                """SELECT fence_token FROM ledger_jobs
                    WHERE id=:j AND state IN ('RUNNING','RECOVERING')
                      AND (lease_until IS NULL OR lease_until>clock_timestamp())
                    FOR UPDATE""", j=job_id)
            if not jobs or (fence is not None and str(jobs[0][0]) != str(fence)):
                raise ProductError("checkpoint job is no longer active")
            rows = con.run(
                """SELECT id,state,pause_requested,owner_id FROM agent_turns
                    WHERE job_id=:j FOR UPDATE""", j=job_id)
            if not rows or rows[0][1] not in ("RUNNING", "RECOVERING"):
                raise ProductError("turn is not active")
            updated = con.run(
                """UPDATE agent_turns
                      SET checkpoint=(:c)::jsonb, checkpoint_seq=:s,
                          checkpoint_safe=:f
                    WHERE id=:i AND checkpoint_seq<:s
                    RETURNING checkpoint_seq""",
                c=raw, s=seq, f=bool(safe), i=rows[0][0])
            if not updated:
                return False
            con.run(
                """INSERT INTO agent_execution_events(tenant_id,job_id,stage,detail)
                   VALUES(current_setting('app.tenant_id'),:j,'loop_checkpoint',(:d)::jsonb)""",
                j=job_id, d=json.dumps({"seq": seq, "safe": bool(safe)}))
            turn_id, _, pause_requested, owner = rows[0]
            if safe and pause_requested:
                from . import loop_budget

                self.ledger.cancel_job(job_id, tenant=owner, connection=con)
                loop_budget.cancel_children(self.ledger, con, job_id, owner)
                self.finish_turn_in_transaction(con, turn_id, "PAUSED")
                con.run("""UPDATE agent_executions SET state='CANCELLED',updated_at=now()
                            WHERE job_id=:j""", j=job_id)
                con.run(
                    """INSERT INTO agent_execution_events(tenant_id,job_id,stage,detail)
                       VALUES(current_setting('app.tenant_id'),:j,'loop_paused',CAST(:d AS JSONB))""",
                    j=job_id, d=json.dumps({"seq": seq}))
                return "PAUSED"
        return True

    def complete_turn(self, turn, files, assistant_message, result, checkpoint,
                      *, expected_fence=None):
        """Publish staged object references only in the winning turn transaction."""
        owner, session_id, job_id = turn['owner_id'], turn['session_id'], turn['job_id']
        with self.ledger._tx() as con:
            # Use the same job -> turn lock order as adoption. A task-level
            # cancellation may have won before its product update is visible.
            jobs = con.run(
                "SELECT state,fence_token FROM ledger_jobs WHERE id=:j AND tenant=:o FOR UPDATE",
                j=job_id, o=owner)
            if not jobs or jobs[0][0] in TERMINAL:
                return False
            if expected_fence is not None and str(jobs[0][1]) != str(expected_fence):
                raise StaleFence("job fence has changed")
            expired = con.run(
                """SELECT (j.payload->>'hard_deadline_at')::bigint <= EXTRACT(EPOCH FROM clock_timestamp())
                       OR b.deadline_at<=clock_timestamp()
                     FROM ledger_jobs j LEFT JOIN loop_budgets b ON b.job_id=j.id WHERE j.id=:j""", j=job_id)
            if expired[0][0]:
                return False
            if not self.finish_turn_in_transaction(
                    con, turn['id'], 'SUCCEEDED', assistant_message, result, checkpoint):
                return False
            current = dict(con.run(
                """SELECT name,bytes FROM session_files
                    WHERE session_id=:s AND deleted=FALSE""", s=session_id))
            added = sum(name not in current for name, _, _ in files)
            growth = sum(len(raw) - current.get(name, 0) for name, raw, _ in files)
            if added and not self.check_quota(
                    owner, 'files_per_session', added, connection=con, session_id=session_id):
                raise ProductError('workspace file quota exceeded')
            if growth > 0 and not self.check_quota(
                    owner, 'session_bytes', growth, connection=con, session_id=session_id):
                raise ProductError('workspace quota exceeded')
            for name, raw, key in sorted(files):
                is_artifact = name.endswith('.md') or name not in current
                stored = self.commit_file(owner, session_id, name, raw,
                                          artifact=is_artifact, connection=con,
                                          object_key=key)
                if is_artifact:
                    con.run(
                        """INSERT INTO workspace_artifacts(
                               id,tenant_id,session_id,execution_id,service_revision_id,
                               name,file_version)
                           SELECT :i,s.tenant_id,s.id,e.id,s.service_revision_id,:n,:v
                             FROM agent_sessions s
                             JOIN agent_turns t ON t.session_id=s.id
                             JOIN agent_executions e ON e.turn_id=t.id AND e.job_id=:j
                            WHERE s.id=:s AND s.owner_id=:o AND t.id=:t""",
                        i=_id(), s=session_id, o=owner, t=turn['id'], j=job_id,
                        n=name, v=stored['version'])
            con.run("""UPDATE agent_executions SET state='SUCCEEDED', updated_at=now()
                       WHERE job_id=:j AND turn_id=:t""", j=job_id, t=turn['id'])
            return True

    def workspace_artifacts(self, owner, session_id, artifact_id=None):
        """Read execution outputs in this session, including pinned versions."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT a.id,a.session_id,a.execution_id,a.service_revision_id,
                          a.name,a.file_version,v.bytes,v.sha256,a.created_at,v.object_key,a.expires_at
                     FROM workspace_artifacts a
                     JOIN agent_sessions s ON s.id=a.session_id
                     JOIN session_file_versions v ON v.session_id=a.session_id
                         AND v.name=a.name AND v.version=a.file_version
                    WHERE s.owner_id=:o AND a.session_id=:s AND a.expires_at>now()
                      AND (:i::text IS NULL OR a.id=:i)
                    ORDER BY a.created_at DESC,a.id""",
                o=owner, s=session_id, i=artifact_id)
            fields = ('id', 'workspace_id', 'execution_id', 'service_revision_id',
                      'name', 'file_version', 'bytes', 'sha256', 'created_at', 'object_key', 'expires_at')
            return [dict(zip(fields, row)) for row in rows]

    def share_workspace_artifact(self, owner, session_id, artifact_id, project_id):
        """Publish a pinned artifact to the session's explicitly selected project."""
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            rows = con.run(
                """SELECT a.name,v.sha256,v.bytes,v.object_key
                     FROM workspace_artifacts a
                     JOIN agent_sessions s ON s.id=a.session_id
                     JOIN projects p ON p.id=s.project_id AND p.deployment_id=s.deployment_id
                     JOIN session_file_versions v ON v.session_id=a.session_id
                          AND v.name=a.name AND v.version=a.file_version
                    WHERE a.id=:a AND s.id=:s AND s.owner_id=:o AND p.owner_id=:o
                      AND p.id=:p AND p.state='ACTIVE'
                      AND a.expires_at>now() FOR SHARE OF a,p""",
                a=artifact_id, s=session_id, o=owner, p=project_id)
            if not rows or not rows[0][3]:
                raise ProductError('artifact or project not found')
            name, digest, size, key = rows[0]
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k='project-file:' + project_id + '/' + name)
            existing = con.run(
                "SELECT source_artifact_id FROM project_files WHERE project_id=:p AND name=:n",
                p=project_id, n=name)
            if existing:
                if existing[0][0] != artifact_id:
                    raise ProductError('project already has a file with this name')
            else:
                if not self.check_quota(owner, 'project_files', connection=con, project_id=project_id):
                    raise ProductError('project file quota exceeded')
                if not self.check_quota(owner, 'project_bytes', size, connection=con,
                                        project_id=project_id):
                    raise ProductError('project workspace quota exceeded')
                con.run(
                    """INSERT INTO project_files(project_id,name,sha256,bytes,object_key,
                           artifact,source_artifact_id) VALUES(:p,:n,:h,:b,:k,TRUE,:a)""",
                    p=project_id, n=name, h=digest, b=size, k=key, a=artifact_id)
            return {'project_id': project_id, 'name': name, 'artifact_id': artifact_id}

    def collect_expired_workspace_artifacts(self, limit=100):
        """Remove expired publication references across tenants in bounded batches."""
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """WITH expired AS (
                     SELECT id FROM workspace_artifacts WHERE expires_at<=now()
                     ORDER BY expires_at LIMIT :n FOR UPDATE SKIP LOCKED
                   ) DELETE FROM workspace_artifacts a USING expired e
                     WHERE a.id=e.id RETURNING a.id""", n=limit)
            return len(rows)

    def context(self, turn_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT t.id,t.session_id,t.seq,t.input_text,s.version_id,s.agent_id,s.owner_id
                     FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                    WHERE t.id=:i""", i=turn_id)
            if not rows:
                return None
            t = rows[0]
            v = con.run(
                """SELECT id,seq,mode,system_prompt,source,runtime_kind,model_connection_id
                     FROM agent_versions WHERE id=:v""", v=t[4])[0]
            hist = con.run(
                """SELECT input_text,assistant_message,checkpoint FROM agent_turns
                    WHERE session_id=:s AND state='SUCCEEDED' AND seq < :n ORDER BY seq""",
                s=t[1], n=t[2])
            history = []
            checkpoint = None
            for h in hist[-11:]:
                history.append({'role': 'user', 'content': {'text': h[0]}})
                history.append({'role': 'assistant', 'content': h[1]})
                if h[2] is not None:
                    checkpoint = h[2]
            files = con.run(
                """SELECT name,sha256,bytes,artifact FROM session_files
                    WHERE session_id=:s AND deleted=FALSE ORDER BY name""", s=t[1])
            return {'turn_id': t[0], 'session_id': t[1], 'seq': t[2],
                    'input': t[3], 'version_id': t[4], 'agent_id': t[5],
                    'owner_id': t[6], 'mode': v[2], 'system_prompt': v[3],
                    'source': v[4], 'runtime_kind': v[5],
                    'model_connection_id': v[6], 'history': history,
                    'checkpoint': checkpoint,
                    'files': [{'name': f[0], 'sha256': f[1], 'bytes': f[2],
                               'artifact': f[3]} for f in files]}

    # -------------------------------------------------------------- workspace
    def list_files(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT f.name,f.sha256,f.bytes,f.revision,f.version,f.artifact,f.created_at
                     FROM session_files f JOIN agent_sessions s ON s.id=f.session_id
                    WHERE f.session_id=:s AND s.owner_id=:o AND f.deleted=FALSE
                    ORDER BY f.name""", s=session_id, o=owner)
            return [{'name': r[0], 'sha256': r[1], 'bytes': r[2],
                     'revision': r[3], 'version': r[4], 'artifact': r[5],
                     'created_at': r[6]} for r in rows]

    def _require_project(self, con, owner, project_id):
        rows = con.run(
            "SELECT id FROM projects WHERE id=:i AND owner_id=:o AND state='ACTIVE'",
            i=project_id, o=owner)
        if not rows:
            raise ProductError('project not found')

    def project_file_object_key(self, owner, project_id, name):
        return 'project-%s/%s/%s' % (owner, project_id, name)

    def list_project_files(self, owner, project_id):
        with self.ledger._tx() as con:
            self._require_project(con, owner, project_id)
            rows = con.run(
                """SELECT name,sha256,bytes,artifact,created_at,updated_at
                     FROM active_project_files WHERE project_id=:i ORDER BY name""",
                i=project_id)
        return [{'name': r[0], 'sha256': r[1], 'bytes': r[2],
                 'artifact': r[3], 'created_at': r[4], 'updated_at': r[5]}
                for r in rows]

    def get_project_file(self, owner, project_id, name):
        with self.ledger._tx() as con:
            self._require_project(con, owner, project_id)
            rows = con.run(
                """SELECT name,sha256,bytes,artifact,object_key
                     FROM active_project_files
                    WHERE project_id=:i AND name=:n""",
                i=project_id, n=name)
        if not rows:
            return None
        r = rows[0]
        return {'name': r[0], 'sha256': r[1], 'bytes': r[2],
                'artifact': r[3], 'object_key': r[4]}

    def commit_project_file(self, owner, project_id, name, data, artifact=False):
        name = str(name or '').strip()
        if not name or '..' in name or len(name.encode()) > 200:
            raise ProductError('invalid project file name')
        from . import limits
        file_limit = limits.get(self.ledger, 'project_file_max_bytes')
        if len(data) > file_limit:
            raise ProductError('project file exceeds %d bytes' % file_limit)
        digest = hashlib.sha256(data).hexdigest()
        object_key = self.project_file_object_key(owner, project_id, name)
        with self.ledger._tx() as con:
            self._require_project(con, owner, project_id)
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k='project-file:' + project_id + '/' + name)
            existing = con.run(
                "SELECT sha256,artifact FROM project_files WHERE project_id=:i AND name=:n",
                i=project_id, n=name)
            if existing and existing[0][0] == digest:
                artifact = artifact or bool(existing[0][1])
            con.run(
                """INSERT INTO project_files(project_id,name,sha256,bytes,object_key,artifact)
                   VALUES(:p,:n,:h,:b,:k,:a)
                   ON CONFLICT (project_id,name) DO UPDATE SET
                     sha256=EXCLUDED.sha256, bytes=EXCLUDED.bytes,
                     object_key=EXCLUDED.object_key, artifact=EXCLUDED.artifact,
                     source_artifact_id=NULL,
                     updated_at=now()""",
                p=project_id, n=name, h=digest, b=len(data), k=object_key,
                a=bool(artifact))
        return {'name': name, 'sha256': digest, 'bytes': len(data)}

    def project_files_for_context(self, owner, session):
        """Shared project files for turn context (read-only S3-backed)."""
        project_id = session.get('project_id')
        if not project_id or session.get('service_mode') != 'session':
            return []
        with self.ledger._tx() as con:
            self._require_project(con, owner, project_id)
            rows = con.run(
                """SELECT name,sha256,bytes,artifact,object_key
                     FROM active_project_files WHERE project_id=:i ORDER BY name""",
                i=project_id)
        session_files = {f['name'] for f in self.turn_files(session['id'])}
        return [{'name': r[0], 'sha256': r[1], 'bytes': r[2],
                 'artifact': r[3], 'object_key': r[4], 'project': True}
                for r in rows if r[0] not in session_files]

    def file(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT f.name,f.sha256,f.bytes,f.revision,f.version,f.artifact,f.created_at
                     FROM session_files f JOIN agent_sessions s ON s.id=f.session_id
                    WHERE f.session_id=:s AND s.owner_id=:o AND f.name=:n AND f.deleted=FALSE""",
                s=session_id, o=owner, n=name)
            if not rows:
                return None
            r = rows[0]
            return {'name': r[0], 'sha256': r[1], 'bytes': r[2],
                    'revision': r[3], 'version': r[4], 'artifact': r[5],
                    'created_at': r[6]}

    def list_file_versions(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.version,v.sha256,v.bytes,v.revision,v.artifact,v.created_at
                     FROM session_file_versions v
                     JOIN agent_sessions s ON s.id=v.session_id
                    WHERE v.session_id=:s AND s.owner_id=:o AND v.name=:n
                    ORDER BY v.version DESC""",
                s=session_id, o=owner, n=name)
            return [{'version': r[0], 'sha256': r[1], 'bytes': r[2],
                     'revision': r[3], 'artifact': r[4], 'created_at': r[5]}
                    for r in rows]

    def file_version(self, owner, session_id, name, version):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.version,v.sha256,v.bytes,v.revision,v.artifact,v.created_at
                     FROM session_file_versions v
                     JOIN agent_sessions s ON s.id=v.session_id
                    WHERE v.session_id=:s AND s.owner_id=:o
                      AND v.name=:n AND v.version=:ver""",
                s=session_id, o=owner, n=name, ver=version)
            if not rows:
                return None
            r = rows[0]
            return {'version': r[0], 'sha256': r[1], 'bytes': r[2],
                    'revision': r[3], 'artifact': r[4], 'created_at': r[5]}

    def file_object_key(self, owner, session_id, name, version=None):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.object_key FROM session_file_versions v
                    JOIN agent_sessions s ON s.id=v.session_id
                   WHERE v.session_id=:s AND s.owner_id=:o AND v.name=:n
                     AND v.version=COALESCE(:v::int, (
                         SELECT f.version FROM session_files f
                          WHERE f.session_id=v.session_id AND f.name=v.name AND NOT f.deleted))""",
                s=session_id, o=owner, n=name, v=version)
            return rows[0][0] if rows else None

    def register_workspace_stage(self, owner, session_id, object_key):
        with self.ledger._tx() as con:
            if not con.run("SELECT id FROM agent_sessions WHERE id=:s AND owner_id=:o",
                           s=session_id, o=owner):
                raise ProductError('session not found')
            con.run(
                """INSERT INTO workspace_staging(tenant_id,object_key,owner_id,session_id)
                   VALUES(current_setting('app.tenant_id'),:k,:o,:s)""", k=object_key, o=owner, s=session_id)

    def discard_workspace_stage(self, object_key):
        with self.ledger._tx() as con:
            con.run(
                """UPDATE workspace_staging SET state='CLEANUP',next_check_at=now()
                    WHERE object_key=:k AND state <> 'COMMITTED'""", k=object_key)

    @staticmethod
    def reference_workspace_stage(con, object_key):
        if not object_key:
            return
        rows = con.run(
            """SELECT state,expires_at>now() FROM workspace_staging
                WHERE object_key=:k FOR UPDATE""", k=object_key)
        if not rows:
            # Preserve internal callers that already have a committed locator.
            con.run(
                """INSERT INTO workspace_staging(tenant_id,object_key,owner_id,session_id,state)
                   SELECT s.tenant_id,:k,s.owner_id,v.session_id,'COMMITTED'
                     FROM session_file_versions v JOIN agent_sessions s ON s.id=v.session_id
                    WHERE v.object_key=:k LIMIT 1 ON CONFLICT DO NOTHING""", k=object_key)
            return
        if rows[0][0] == 'COMMITTED':
            return
        if rows[0][0] != 'PENDING' or not rows[0][1]:
            raise ProductError('workspace stage expired or unavailable')
        con.run("UPDATE workspace_staging SET state='COMMITTED' WHERE object_key=:k", k=object_key)

    def commit_file(self, owner, session_id, name, data, artifact=False,
                    connection=None, object_key=None):
        digest = hashlib.sha256(data).hexdigest()
        with (nullcontext(connection) if connection is not None else self.ledger._tx()) as con:
            rows = con.run(
                """SELECT revision FROM agent_sessions WHERE id=:s AND owner_id=:o FOR UPDATE""",
                s=session_id, o=owner)
            if not rows:
                raise ProductError('session not found')
            rev = rows[0][0]
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",
                    k=session_id + '/' + name)
            current = con.run(
                """SELECT version,sha256,artifact FROM session_files
                    WHERE session_id=:s AND name=:n""",
                s=session_id, n=name)
            if current and current[0][1] == digest:
                artifact = artifact or bool(current[0][2])
                con.run(
                    """UPDATE session_files SET revision=:r,artifact=:a,deleted=FALSE
                        WHERE session_id=:s AND name=:n""",
                    r=rev, a=artifact, s=session_id, n=name)
                if object_key:
                    locator = con.run(
                        """UPDATE session_file_versions SET object_key=COALESCE(object_key,:k)
                            WHERE session_id=:s AND name=:n AND version=:v
                            RETURNING object_key""",
                        k=object_key, s=session_id, n=name, v=current[0][0])
                    if locator and locator[0][0] == object_key:
                        self.reference_workspace_stage(con, object_key)
                    else:
                        con.run(
                            """UPDATE workspace_staging SET state='CLEANUP',next_check_at=now()
                                WHERE object_key=:k AND state='PENDING'""", k=object_key)
                return {'name': name, 'sha256': digest, 'bytes': len(data),
                        'revision': rev, 'version': int(current[0][0]),
                        'artifact': artifact, 'unchanged': True}
            history = con.run(
                """SELECT COALESCE(MAX(version),0) FROM session_file_versions
                    WHERE session_id=:s AND name=:n""",
                s=session_id, n=name)
            version = max(int(history[0][0] or 0),
                          int(current[0][0]) if current else 0) + 1
            if version > self._limit_value('file_versions_per_file_max'):
                raise ProductError('file version quota exceeded')
            con.run(
                """INSERT INTO session_file_versions(tenant_id,session_id,name,version,sha256,
                       bytes,revision,artifact,object_key)
                   VALUES(current_setting('app.tenant_id'),:s,:n,:v,:h,:b,:r,:a,:k)""",
                s=session_id, n=name, v=version, h=digest, b=len(data),
                r=rev, a=artifact, k=object_key)
            con.run(
                """INSERT INTO session_files(tenant_id,session_id,name,sha256,bytes,revision,
                       version,artifact)
                   VALUES(current_setting('app.tenant_id'),:s,:n,:h,:b,:r,:v,:a)
                   ON CONFLICT(session_id,name) DO UPDATE SET sha256=excluded.sha256,
                     bytes=excluded.bytes,revision=excluded.revision,
                     version=excluded.version,artifact=excluded.artifact,
                     deleted=FALSE,created_at=now()""",
                s=session_id, n=name, h=digest, b=len(data), r=rev,
                v=version, a=artifact)
            self.reference_workspace_stage(con, object_key)
            return {'name': name, 'sha256': digest, 'bytes': len(data),
                    'revision': rev, 'version': version, 'artifact': artifact}

    def delete_file(self, owner, session_id, name):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE session_files f SET deleted=TRUE
                     FROM agent_sessions s
                    WHERE f.session_id=s.id AND f.session_id=:s AND s.owner_id=:o
                      AND f.name=:n RETURNING f.name""",
                s=session_id, o=owner, n=name)
            return bool(rows)

    # ---------------------------------------------------------- model/usage
    def model_connection(self, owner, connection_id=None):
        with self.ledger._tx() as con:
            if connection_id:
                rows = con.run(
                    """SELECT id,name,base_url,model,secret_ref,state FROM model_connections
                        WHERE id=:i AND owner_id=:o""", i=connection_id, o=owner)
            else:
                rows = con.run(
                    """SELECT id,name,base_url,model,secret_ref,state FROM model_connections
                        WHERE owner_id=:o AND state='ACTIVE' ORDER BY created_at LIMIT 1""", o=owner)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'name': r[1], 'base_url': r[2], 'model': r[3],
                    'secret_ref': r[4], 'state': r[5]}

    def create_model_connection(self, owner, name, base_url, model, secret_ref):
        with self.ledger._tx() as con:
            cid = _id()
            con.run(
                """INSERT INTO model_connections(tenant_id,id,owner_id,name,base_url,model,secret_ref)
                   VALUES(current_setting('app.tenant_id'),:i,:o,:n,:b,:m,:s)""",
                i=cid, o=owner, n=name, b=base_url, m=model, s=secret_ref)
            return cid

    def finish_tool_invocations_for_job(self, job_id, state, error=None):
        if state not in ('SUCCEEDED', 'FAILED', 'CANCELLED', 'UNKNOWN',
                         'PARTIAL'):
            return
        with self.ledger._tx() as con:
            con.run("""UPDATE tool_invocations SET state=:st,error=:e,
                           finished_at=now()
                        WHERE job_id=:j AND state IN ('STARTED','PENDING')
                          AND managed_by='job'""",
                    st=state, e=str(error or '')[:500] or None, j=job_id)

    def record_usage(self, owner, kind, quantity=1, unit='count', agent_id=None,
                     session_id=None, execution_id=None, detail=None,
                     application_id=None, end_user_id=None, event_key=None,
                     tenant_id=None, dedupe_execution=False):
        from provider.task_ledger import _effective_tenant
        tenant = tenant_id or _effective_tenant()
        with self.ledger._tx(tenant=tenant) as con:
            if event_key is not None:
                if dedupe_execution:
                    rows = con.run(
                        """INSERT INTO usage_events(id,owner_id,tenant_id,application_id,
                               end_user_id,agent_id,session_id,execution_id,kind,quantity,
                               unit,detail,event_key)
                           SELECT :i,:o,:t,:app,:eu,:a,:s,:e,:k,:q,:u,(:d)::jsonb,:ek
                             FROM (SELECT 1) AS _once
                            WHERE NOT EXISTS (
                              SELECT 1 FROM usage_events
                               WHERE tenant_id=:t AND owner_id=:o AND kind=:k
                                 AND session_id IS NOT DISTINCT FROM CAST(:s AS TEXT)
                                 AND execution_id IS NOT DISTINCT FROM CAST(:e AS TEXT))
                           ON CONFLICT (tenant_id,event_key) WHERE event_key IS NOT NULL
                           DO NOTHING RETURNING id""",
                        i=_id(), o=owner, t=tenant, app=application_id,
                        eu=end_user_id, a=agent_id, s=session_id, e=execution_id,
                        k=kind, q=quantity, u=unit, d=json.dumps(detail or {}),
                        ek=event_key)
                else:
                    rows = con.run(
                        """INSERT INTO usage_events(id,owner_id,tenant_id,application_id,
                               end_user_id,agent_id,session_id,execution_id,kind,quantity,
                               unit,detail,event_key)
                           VALUES(:i,:o,:t,:app,:eu,:a,:s,:e,:k,:q,:u,(:d)::jsonb,:ek)
                           ON CONFLICT (tenant_id,event_key) WHERE event_key IS NOT NULL
                           DO NOTHING RETURNING id""",
                        i=_id(), o=owner, t=tenant, app=application_id,
                        eu=end_user_id, a=agent_id, s=session_id, e=execution_id,
                        k=kind, q=quantity, u=unit, d=json.dumps(detail or {}),
                        ek=event_key)
                return bool(rows)
            con.run(
                """INSERT INTO usage_events(id,owner_id,tenant_id,application_id,
                       end_user_id,agent_id,session_id,execution_id,kind,quantity,
                       unit,detail)
                   VALUES(:i,:o,:t,:app,:eu,:a,:s,:e,:k,:q,:u,(:d)::jsonb)""",
                i=_id(), o=owner, t=tenant, app=application_id,
                eu=end_user_id, a=agent_id, s=session_id, e=execution_id,
                k=kind, q=quantity, u=unit, d=json.dumps(detail or {}))
            return True

    def record_model_usage(self, session, execution_id, source, connection_id, started,
                           result=None, event_key=None):
        usage = (result or {}).get("usage") or {}
        return self.record_usage(
            session["owner_id"], "model_call" if result is not None else "model_call_failed",
            1, "call", agent_id=session["agent_id"], session_id=session["id"],
            execution_id=execution_id, application_id=session.get("application_id"),
            end_user_id=session.get("end_user_id"),
            tenant_id=session.get("tenant_id"), event_key=event_key,
            detail={"connection_id": connection_id, "source": source,
                    "input_tokens": int(usage.get("input_tokens") or 0),
                    "output_tokens": int(usage.get("output_tokens") or 0),
                    "latency_ms": max(0, int((time.monotonic() - started) * 1000))})

    def model_usage(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT u.detail->>'connection_id',c.name,u.detail->>'source',
                          count(*) FILTER (WHERE u.kind='model_call'),
                          count(*) FILTER (WHERE u.kind='model_call_failed'),
                          COALESCE(sum((u.detail->>'input_tokens')::bigint),0),
                          COALESCE(sum((u.detail->>'output_tokens')::bigint),0),
                          COALESCE(round(avg((u.detail->>'latency_ms')::bigint)),0)
                   FROM usage_events u LEFT JOIN model_connections c
                     ON c.owner_id=u.owner_id AND c.id=u.detail->>'connection_id'
                   WHERE u.owner_id=:o AND u.kind IN ('model_call','model_call_failed')
                     AND u.detail->>'source' IN ('inference','memory')
                     AND u.created_at >= now() - interval '7 days'
                   GROUP BY 1,2,3 ORDER BY 4 DESC,5 DESC,1,3""", o=owner)
        price_in, price_out = config.MODEL_PRICE_INPUT_1M, config.MODEL_PRICE_OUTPUT_1M
        items = [dict(connection_id=r[0], name=r[1], source=r[2], succeeded=r[3],
                 failed=r[4], input_tokens=int(r[5]), output_tokens=int(r[6]),
                 average_latency_ms=int(r[7])) for r in rows]
        if price_in or price_out:
            for it in items:
                it['estimated_cost'] = round(
                    it['input_tokens'] / 1e6 * price_in
                    + it['output_tokens'] / 1e6 * price_out, 6)
        return {"window_days": 7, "items": items,
                "pricing": {"input_per_1m": price_in,
                            "output_per_1m": price_out}}

    def usage_by_service(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT d.id,d.name,d.service_mode,
                          COALESCE(SUM(u.quantity) FILTER (WHERE u.kind='turn'),0),
                          COALESCE(SUM((u.detail->>'input_tokens')::int),0),
                          COALESCE(SUM((u.detail->>'output_tokens')::int),0),
                          COALESCE(SUM(u.quantity) FILTER (WHERE u.kind='model_call'),0)
                     FROM usage_events u
                     JOIN agent_sessions s ON s.id=u.session_id
                     JOIN agent_deployments d ON d.id=s.deployment_id
                    WHERE u.owner_id=:o AND u.session_id IS NOT NULL
                    GROUP BY d.id,d.name,d.service_mode ORDER BY 4 DESC""",
                o=owner)
        price_in, price_out = config.MODEL_PRICE_INPUT_1M, config.MODEL_PRICE_OUTPUT_1M
        items = [{'deployment_id': r[0], 'name': r[1], 'service_mode': r[2],
                  'turns': int(r[3]), 'input_tokens': int(r[4]),
                  'output_tokens': int(r[5]), 'model_calls': int(r[6])}
                 for r in rows]
        if price_in or price_out:
            for it in items:
                it['estimated_cost'] = round(
                    it['input_tokens'] / 1e6 * price_in
                    + it['output_tokens'] / 1e6 * price_out, 6)
        return {'items': items, 'pricing': {'input_per_1m': price_in,
                                            'output_per_1m': price_out}}

    def usage(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT kind,COALESCE(SUM(quantity),0) FROM usage_events
                    WHERE owner_id=:o GROUP BY kind""", o=owner)
            totals = {r[0]: int(r[1]) for r in rows}
            recent = con.run(
                """SELECT kind,quantity,unit,detail,created_at FROM usage_events
                    WHERE owner_id=:o ORDER BY created_at DESC LIMIT 20""", o=owner)
            staging = con.run(
                """SELECT state,count(*) FROM workspace_staging
                    WHERE owner_id=:o GROUP BY state""", o=owner)
            return {'totals': totals, 'workspace_staging': {r[0]: int(r[1]) for r in staging},
                    'recent': [{'kind': r[0], 'quantity': r[1], 'unit': r[2],
                                'detail': r[3], 'created_at': r[4]} for r in recent]}

    def audit(self, owner, actor, action, resource=None, detail=None,
              application_id=None, end_user_id=None, connection=None):
        with (nullcontext(connection) if connection is not None else self.ledger._tx()) as con:
            con.run(
                """INSERT INTO audit_events(id,owner_id,tenant_id,application_id,
                       end_user_id,actor,action,resource,detail)
                   VALUES(:i,:o,:t,:app,:eu,:a,:ac,:r,(:d)::jsonb)""",
                i=_id(), o=owner, t=_effective_tenant(), app=application_id,
                eu=end_user_id, a=actor, ac=action, r=resource,
                d=json.dumps(detail or {}))

    def recent_audit(self, owner=None, limit=100):
        with self.ledger._tx() as con:
            if owner:
                rows = con.run(
                    """SELECT owner_id,actor,action,resource,detail,created_at
                         FROM audit_events WHERE owner_id=:o ORDER BY created_at DESC LIMIT :l""",
                    o=owner, l=limit)
            else:
                rows = con.run(
                    """SELECT owner_id,actor,action,resource,detail,created_at
                         FROM audit_events ORDER BY created_at DESC LIMIT :l""", l=limit)
            return [{'owner_id': r[0], 'actor': r[1], 'action': r[2],
                     'resource': r[3], 'detail': r[4], 'created_at': r[5]}
                    for r in rows]

    # --------------------------------------------------------- runtime bridge
    def turn_by_job(self, job_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,session_id,owner_id,seq,input_text,state,job_id,
                          application_id,end_user_id
                     FROM agent_turns WHERE job_id=:j""", j=job_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'session_id': r[1], 'owner_id': r[2],
                    'seq': r[3], 'input': r[4], 'state': r[5], 'job_id': r[6],
                    'application_id': r[7], 'end_user_id': r[8]}

    def create_execution(self, turn, job_id, runtime_kind, version_id):
        with self.ledger._tx() as con:
            eid = _id()
            rows = con.run(
                """INSERT INTO agent_executions(tenant_id,id,turn_id,job_id,runtime_kind,
                       version_id,application_id,end_user_id,state)
                   SELECT t.tenant_id,:i,t.id,:j,:k,:v,t.application_id,t.end_user_id,'QUEUED'
                     FROM agent_turns t WHERE t.id=:t
                   ON CONFLICT (job_id) DO UPDATE SET
                     turn_id=excluded.turn_id, runtime_kind=excluded.runtime_kind,
                     version_id=excluded.version_id,
                     application_id=excluded.application_id,
                     end_user_id=excluded.end_user_id, state='QUEUED',
                     updated_at=now()
                   RETURNING id""",
                i=eid, t=turn['id'], j=job_id, k=runtime_kind, v=version_id)
            return rows[0][0]

    def start_turn(self, turn_id, job_id):
        with self.ledger._tx() as con:
            con.run("""UPDATE agent_turns SET state='RUNNING'
                        WHERE id=:t AND state='QUEUED'""", t=turn_id)
            con.run("""UPDATE agent_executions SET state='RUNNING', updated_at=now()
                        WHERE job_id=:j AND state='QUEUED'""", j=job_id)

    def execution_by_job(self, job_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,turn_id,job_id,runtime_kind,runtime_ref,version_id,state,
                          model_calls,input_tokens,output_tokens,
                          application_id,end_user_id
                     FROM agent_executions WHERE job_id=:j""", j=job_id)
            if not rows:
                return None
            r = rows[0]
            return {'id': r[0], 'turn_id': r[1], 'job_id': r[2],
                    'runtime_kind': r[3], 'runtime_ref': r[4], 'version_id': r[5],
                    'state': r[6], 'model_calls': r[7], 'input_tokens': r[8],
                    'output_tokens': r[9], 'application_id': r[10],
                    'end_user_id': r[11]}

    def reserve_model_call(self, job_id, limit):
        with self.ledger._tx() as con:
            active = con.run(
                """SELECT id FROM agent_turns
                    WHERE job_id=:j AND state IN ('RUNNING','RECOVERING')
                      FOR UPDATE""", j=job_id)
            if not active:
                return False
            return bool(con.run(
                """UPDATE agent_executions
                      SET model_calls=model_calls+1, updated_at=now()
                    WHERE job_id=:j AND model_calls<:limit
                    RETURNING job_id""", j=job_id, limit=limit))

    def update_execution(self, job_id, runtime_ref=None, state=None,
                         model_calls=0, input_tokens=0, output_tokens=0):
        with self.ledger._tx() as con:
            con.run(
                """UPDATE agent_executions SET runtime_ref=COALESCE(:r,runtime_ref),
                       state=CASE WHEN state IN ('SUCCEEDED','FAILED','CANCELLED')
                                  THEN state ELSE COALESCE(:s,state) END,
                       model_calls=model_calls+:mc,
                       input_tokens=input_tokens+:it, output_tokens=output_tokens+:ot,
                       updated_at=now() WHERE job_id=:j""",
                j=job_id, r=runtime_ref, s=state, mc=model_calls,
                it=input_tokens, ot=output_tokens)

    @staticmethod
    def lock_session_events(con, job_id):
        # Event writers take this advisory lock before allocating a serial ID.
        # It keeps per-session commit order compatible with SSE replay cursors.
        rows = con.run("SELECT session_id FROM agent_turns WHERE job_id=:j", j=job_id)
        if rows:
            con.run("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))",
                    k="stream-session:" + rows[0][0])

    def record_model_delta(self, owner, job_id, text):
        with self.ledger._tx() as con:
            active = con.run(
                """SELECT j.id FROM ledger_jobs j
                     JOIN agent_turns t ON t.job_id=j.id
                    WHERE j.id=:j AND j.tenant=:o
                      AND j.state IN ('RUNNING','RECOVERING')
                      AND j.lease_until>now()
                      AND t.state IN ('RUNNING','RECOVERING')
                    FOR UPDATE OF j,t""", j=job_id, o=owner)
            if not active:
                return False
            self.lock_session_events(con, job_id)
            con.run(
                """INSERT INTO agent_execution_events(tenant_id,job_id,stage,detail)
                   VALUES(current_setting('app.tenant_id'),:j,'model_text_delta',(:d)::jsonb)""",
                j=job_id, d=json.dumps({"text": text}))
            return True

    def record_execution_event(self, job_id, stage, detail=None):
        """Append a timing stage for one execution/job (best-effort caller)."""
        with self.ledger._tx() as con:
            self.lock_session_events(con, job_id)
            if stage in ("guest_first_contact", "workspace_ready", "runtime_create_started"):
                if con.run(
                        "SELECT 1 FROM agent_execution_events WHERE job_id=:j AND stage=:s LIMIT 1",
                        j=job_id, s=stage):
                    return
            con.run(
                """INSERT INTO agent_execution_events(tenant_id,job_id,stage,detail)
                   VALUES(current_setting('app.tenant_id'),:j,:s,(:d)::jsonb)""",
                j=job_id, s=str(stage), d=json.dumps(detail or {}))

    def session_sources(self, owner, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT DISTINCT t.id,d.title,v.seq,c.ref->>'paragraph',v.id
                     FROM agent_turns t
                     JOIN agent_sessions s ON s.id=t.session_id
                     JOIN agent_execution_events e ON e.job_id=t.job_id
                     CROSS JOIN LATERAL jsonb_array_elements(e.detail->'sources') c(ref)
                     JOIN knowledge_versions v ON v.id=c.ref->>'version_id'
                     JOIN knowledge_documents d ON d.id=v.document_id
                    WHERE t.session_id=:s AND t.owner_id=:o AND t.state='SUCCEEDED'
                      AND e.stage='knowledge_sources'
                      AND d.owner_id=:o AND d.state='ACTIVE' AND v.state='ACTIVE'
                      AND d.application_id IS NOT DISTINCT FROM s.application_id
                      AND (d.end_user_id IS NULL OR d.end_user_id=s.end_user_id)
                    ORDER BY t.id,d.title,v.seq,c.ref->>'paragraph',v.id""",
                s=session_id, o=owner)
        sources = {}
        for turn, title, revision, paragraph, _ in rows:
            items = sources.setdefault(turn, [])
            if len(items) < 8:
                items.append({"title": title, "version": revision, "paragraph": int(paragraph) + 1})
        return sources

    def session_events(self, owner, session_id, after=0, limit=100):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT e.id,t.id,e.stage,e.detail,e.created_at
                     FROM agent_execution_events e
                     JOIN agent_turns t ON t.job_id=e.job_id
                    WHERE t.owner_id=:o AND t.session_id=:s AND e.id>:after
                    ORDER BY e.id LIMIT :n""",
                o=owner, s=session_id, after=after, n=min(int(limit), 200))
        return [{"id": row[0], "turn_id": row[1], "stage": row[2],
                 "text": (row[3] or {}).get("text") if row[2] == "model_text_delta" else None,
                 "at": row[4]} for row in rows]

    def execution_events(self, job_id, limit=200):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT stage,detail,created_at FROM agent_execution_events
                    WHERE job_id=:j ORDER BY created_at, id LIMIT :n""",
                j=job_id, n=int(limit))
            return [{"stage": r[0], "detail": r[1], "at": r[2]}
                    for r in rows]

    def record_step(self, owner, job_id, turn_id, step, model, usage, finish_reason, tools):
        with self.ledger._tx() as con:
            jobs = con.run(
                """SELECT state FROM ledger_jobs WHERE id=:j AND tenant=:o FOR UPDATE""",
                j=job_id, o=owner)
            if not jobs or jobs[0][0] in TERMINAL:
                return False
            turns = con.run(
                """SELECT id FROM agent_turns WHERE id=:t AND job_id=:j AND owner_id=:o
                     AND state IN ('RUNNING','RECOVERING') FOR UPDATE""",
                t=turn_id, j=job_id, o=owner)
            if not turns:
                return False
            inserted = con.run(
                """INSERT INTO agent_steps
                       (tenant_id,turn_id,job_id,step_no,model,input_tokens,output_tokens,finish_reason)
                   VALUES(current_setting('app.tenant_id'),:t,:j,:n,:m,:i,:o,:f)
                   ON CONFLICT (turn_id,step_no) DO NOTHING RETURNING id""",
                t=turn_id, j=job_id, n=step, m=model,
                i=usage[0], o=usage[1], f=finish_reason)
            if not inserted:
                return True
            for name, status, duration_ms in tools:
                con.run(
                    """INSERT INTO agent_tool_calls(tenant_id,turn_id,job_id,step_no,tool,status,duration_ms)
                       VALUES(current_setting('app.tenant_id'),:t,:j,:n,:x,:s,:d)""",
                    t=turn_id, j=job_id, n=step, x=name, s=status, d=duration_ms)
            return True

    def turn_steps(self, owner, turn_id):
        with self.ledger._tx() as con:
            turn = con.run(
                "SELECT owner_id FROM agent_turns WHERE id=:t", t=turn_id)
            if not turn or turn[0][0] != owner:
                return None
            steps = con.run(
                """SELECT step_no,model,input_tokens,output_tokens,
                          finish_reason,created_at
                     FROM agent_steps WHERE turn_id=:t ORDER BY step_no""",
                t=turn_id)
            tools = con.run(
                """SELECT step_no,tool,status,duration_ms,error,created_at
                     FROM agent_tool_calls WHERE turn_id=:t
                 ORDER BY step_no, id""", t=turn_id)
            return {
                'steps': [{'step': r[0], 'model': r[1],
                           'input_tokens': r[2], 'output_tokens': r[3],
                           'finish_reason': r[4], 'at': r[5]}
                          for r in steps],
                'tools': [{'step': r[0], 'tool': r[1], 'status': r[2],
                           'duration_ms': r[3], 'error': r[4], 'at': r[5]}
                          for r in tools]}

    def session_owner(self, session_id):
        with self.ledger._tx() as con:
            rows = con.run("SELECT owner_id,agent_id,state FROM agent_sessions WHERE id=:s",
                           s=session_id)
            return rows[0] if rows else None

    def set_turn_job(self, turn_id, job_id):
        self.attach_turn_job(turn_id, job_id)

    def turn_files(self, session_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT name,sha256,bytes,artifact FROM session_files
                    WHERE session_id=:s AND deleted=FALSE ORDER BY name""", s=session_id)
            return [{'name': r[0], 'sha256': r[1], 'bytes': r[2], 'artifact': r[3]}
                    for r in rows]

    # -------------------------------------------------------------- quotas
    def get_quotas(self, owner):
        with self.ledger._tx() as con:
            overrides = {r[0]: int(r[1]) for r in con.run(
                "SELECT key,limit_value FROM owner_quotas WHERE owner_id=:o",
                o=owner)}
            used = {
                "agents": int(con.run(
                    "SELECT count(*) FROM platform_agents WHERE user_id=:o "
                    "AND deleted_at IS NULL", o=owner)[0][0]),
                "sessions": int(con.run(
                    "SELECT count(*) FROM agent_sessions WHERE owner_id=:o",
                    o=owner)[0][0]),
                "versions": int(con.run(
                    "SELECT count(*) FROM agent_versions WHERE owner_id=:o "
                    "AND debug=FALSE", o=owner)[0][0]),
            }
        items = []
        for key, (default, low, high) in DEFAULT_QUOTAS.items():
            items.append({'key': key, 'default': default,
                          'limit': overrides.get(key, default),
                          'override': key in overrides,
                          'min': low, 'max': high})
        return {'items': items, 'usage': used}

    def set_quotas(self, owner, updates):
        if not isinstance(updates, dict) or not updates:
            raise ProductError('quota updates required')
        with self.ledger._tx() as con:
            from .lifecycle import lock_owner
            lock_owner(con, owner)
            for key, value in updates.items():
                if key not in DEFAULT_QUOTAS:
                    raise ProductError('unknown quota key: %s' % key)
                default, low, high = DEFAULT_QUOTAS[key]
                value = int(value)
                if not low <= value <= high:
                    raise ProductError('quota %s must be %d-%d'
                                       % (key, low, high))
                if value == default:
                    con.run("DELETE FROM owner_quotas WHERE owner_id=:o "
                            "AND key=:k", o=owner, k=key)
                else:
                    con.run("""INSERT INTO owner_quotas(tenant_id,owner_id,key,limit_value)
                                  VALUES(current_setting('app.tenant_id'),:o,:k,:v)
                               ON CONFLICT (owner_id,key) DO UPDATE
                                 SET limit_value=EXCLUDED.limit_value,
                                     updated_at=now()""",
                            o=owner, k=key, v=value)
        return self.get_quotas(owner)

    def ops_overview(self, owner, limit=20):
        with self.ledger._tx() as con:
            jobs = {r[0]: int(r[1]) for r in con.run(
                "SELECT state,count(*) FROM ledger_jobs WHERE tenant=:o "
                "GROUP BY state", o=owner)}
            turns = {r[0]: int(r[1]) for r in con.run(
                "SELECT state,count(*) FROM agent_turns WHERE owner_id=:o "
                "GROUP BY state", o=owner)}
            failed = [{'id': r[0], 'kind': r[1], 'attempts': int(r[2]),
                       'error': (r[3] or '')[:300], 'updated_at': r[4]}
                      for r in con.run(
                          """SELECT id,kind,attempts,last_error,updated_at
                               FROM ledger_jobs WHERE tenant=:o AND state='FAILED'
                              ORDER BY updated_at DESC LIMIT :l""",
                          o=owner, l=min(int(limit), 100))]
            release_pending = int(con.run(
                """SELECT count(*) FROM ledger_jobs WHERE tenant=:o
                    AND release_state NOT IN ('NONE','RELEASED')""",
                o=owner)[0][0])
            runtime_entries = int(con.run(
                """SELECT count(*) FROM ledger_jobs WHERE tenant=:o
                    AND runtime_ref IS NOT NULL
                    AND runtime_state NOT IN ('none','released')""",
                o=owner)[0][0])
        pool = []
        pool_by_profile = []
        try:
            with self.ledger._tx() as con:
                if con.run("SELECT to_regclass('public.container_pool_entries')")[0][0]:
                    pool = [{'state': r[0], 'count': int(r[1])} for r in con.run(
                        "SELECT state,count(*) FROM container_pool_entries "
                        "GROUP BY state")]
                    if con.run("SELECT to_regclass('public.vpcs')")[0][0] and con.run(
                            "SELECT count(*) FROM information_schema.columns WHERE table_name='container_pool_entries' AND column_name='profile'")[0][0]:
                        pool_by_profile = [{'profile': r[0], 'state': r[1],
                                            'count': int(r[2])} for r in con.run(
                            "SELECT profile,state,count(*) FROM container_pool_entries "
                            "GROUP BY profile,state ORDER BY profile,state")]
        except Exception:
            pool = []
        active = sum(turns.get(key, 0) for key in
                     ('QUEUED', 'RUNNING', 'RECOVERING'))
        return {'jobs': jobs, 'turns': turns, 'active_turns': active,
                'release_pending': release_pending,
                'runtime_entries': runtime_entries, 'pool': pool,
                'pool_by_profile': pool_by_profile,
                'pool_targets': (lambda rows: [{'profile': str(r[0]),
                                                'desired': int(r[1]),
                                                'ready': int(r[2]),
                                                'pending': int(r[3]),
                                                'weight': int(r[4]),
                                                'updated_at': r[5]} for r in rows])(self._pool_target_rows()),
                'failed': failed}

    def _pool_target_rows(self):
        with self.ledger._tx() as con:
            if con.run("SELECT to_regclass('public.pool_targets')")[0][0]:
                return con.run(
                    """SELECT profile,desired,ready,pending,weight,updated_at
                         FROM pool_targets ORDER BY profile""")
        return []

    # ------------------------------------------------------- notifications
    @staticmethod
    def _notification_url(url):
        from . import mcp_external
        try:
            return mcp_external.validate_url(url)
        except mcp_external.MCPExternalError as exc:
            raise ProductError(str(exc)) from None

    def create_notification(self, owner, url, events=None, secret=''):
        url = self._notification_url(url)
        selected = [event for event in NOTIFICATION_EVENTS
                    if event in (events or ('approval',))]
        if not selected:
            raise ProductError('at least one notification event is required')
        ciphertext = None
        if secret:
            from . import model_gateway
            ciphertext = model_gateway._encrypt(str(secret)[:200])
        with self.ledger._tx() as con:
            channel_id = _id()
            con.run("""INSERT INTO notification_channels(
                           id,owner_id,tenant_id,url,events,secret_ciphertext)
                       VALUES(:i,:o,:t,:u,:e,:s)""",
                    i=channel_id, o=owner, t=_effective_tenant(), u=url,
                    e=selected, s=ciphertext)
        return self.get_notification(owner, channel_id)

    def get_notification(self, owner, channel_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,url,events,secret_ciphertext,state,created_at
                     FROM notification_channels
                    WHERE id=:i AND owner_id=:o AND state!='DELETED'""",
                i=channel_id, o=owner)
        if not rows:
            raise ProductError('notification channel not found')
        r = rows[0]
        return {'id': r[0], 'url': r[1], 'events': list(r[2] or []),
                'has_secret': bool(r[3]), 'state': r[4], 'created_at': r[5]}

    def list_notifications(self, owner):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,url,events,secret_ciphertext,state,created_at
                     FROM notification_channels
                    WHERE owner_id=:o AND state!='DELETED'
                    ORDER BY created_at DESC""", o=owner)
        return [{'id': r[0], 'url': r[1], 'events': list(r[2] or []),
                 'has_secret': bool(r[3]), 'state': r[4],
                 'created_at': r[5]} for r in rows]

    def delete_notification(self, owner, channel_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE notification_channels SET state='DELETED',
                       updated_at=now()
                    WHERE id=:i AND owner_id=:o AND state='ACTIVE'
                    RETURNING id""", i=channel_id, o=owner)
            if not rows:
                raise ProductError('notification channel not found')
        return {'id': channel_id, 'state': 'DELETED'}

    def _notification_post(self, url, secret, body):
        import hmac
        import hashlib as _hashlib
        from . import mcp_external
        raw = json.dumps(body, separators=(",", ":")).encode()
        headers = {}
        if secret:
            headers["X-AgentOne-Signature"] = "sha256=" + hmac.new(
                secret.encode(), raw, _hashlib.sha256).hexdigest()
        try:
            # The same request-time SSRF policy as external MCP; no redirects
            # and no credential forwarding.
            status, _headers, _raw = mcp_external.post_bytes(
                url, headers, raw, timeout=5)
            return 200 <= status < 300
        except Exception:
            log.warning("notification webhook failed for %s", url)
            return False

    def notify_event(self, owner, event, payload):
        """Best-effort fan-out to the owner's active channels."""
        sent = 0
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,url,secret_ciphertext FROM notification_channels
                    WHERE owner_id=:o AND state='ACTIVE' AND CAST(:e AS text) = ANY(events)""",
                o=owner, e=event)
        for channel_id, url, ciphertext in rows:
            secret = ''
            if ciphertext:
                try:
                    from . import model_gateway
                    secret = model_gateway._decrypt(ciphertext) or ''
                except Exception:
                    secret = ''
            body = dict(payload or {})
            body.update({'event': event, 'owner': owner,
                         'channel_id': channel_id})
            if self._notification_post(url, secret, body):
                sent += 1
        return sent

    def test_notification(self, owner, channel_id):
        channel = self.get_notification(owner, channel_id)
        with self.ledger._tx() as con:
            rows = con.run(
                "SELECT secret_ciphertext FROM notification_channels "
                "WHERE id=:i AND owner_id=:o", i=channel_id, o=owner)
        secret = ''
        if rows and rows[0][0]:
            try:
                from . import model_gateway
                secret = model_gateway._decrypt(rows[0][0]) or ''
            except Exception:
                secret = ''
        ok = self._notification_post(
            channel['url'], secret,
            {'event': 'test', 'owner': owner, 'channel_id': channel_id})
        if not ok:
            raise ProductError('notification test failed')
        return {'id': channel_id, 'delivered': True}

    def check_tenant_quota(self, tenant_id=None, connection=None, **ctx):
        """Tenant-level aggregate limits (v65).

        Distinct from owner quotas: a tenant groups many members/owners, so
        limits apply to the tenant's aggregates (versions, active sessions,
        total usage).  If no explicit tenant_quotas row exists, no tenant
        limit is enforced (single-tenant / unconfigured behaviour unchanged);
        an explicitly configured limit blocks the increment with ProductError.
        """
        from provider.task_ledger import _effective_tenant
        tenant = tenant_id or _effective_tenant()
        with (nullcontext(connection) if connection is not None
              else self.ledger._tx()) as con:
            rows = con.run(
                """SELECT version_limit,session_limit,usage_limit
                     FROM tenant_quotas WHERE tenant_id=:t""", t=tenant)
            if not rows:
                return True  # unconfigured: no tenant limit
            version_limit, session_limit, usage_limit = rows[0]
            if ctx.get("check_version"):
                if version_limit is not None:
                    cnt = con.run(
                        """SELECT count(*) FROM agent_versions
                           WHERE owner_id IN (SELECT user_id FROM tenant_members
                                               WHERE tenant_id=:t)
                             AND debug=FALSE""", t=tenant)[0][0]
                    if int(cnt) + int(ctx.get("increment", 1)) > int(version_limit):
                        raise ProductError("tenant version limit reached")
            if ctx.get("check_session"):
                if session_limit is not None:
                    cnt = con.run(
                        """SELECT count(*) FROM agent_sessions
                           WHERE owner_id IN (SELECT user_id FROM tenant_members
                                               WHERE tenant_id=:t)
                             AND state='ACTIVE'""", t=tenant)[0][0]
                    if int(cnt) >= int(session_limit):
                        raise ProductError("tenant session limit reached")
            if ctx.get("check_usage"):
                if usage_limit is not None:
                    used = con.run(
                        """SELECT COALESCE(SUM(quantity),0) FROM usage_events
                           WHERE owner_id IN (SELECT user_id FROM tenant_members
                                               WHERE tenant_id=:t)""",
                        t=tenant)[0][0]
                    if int(used) + int(ctx.get("quantity", 0)) > int(usage_limit):
                        raise ProductError("tenant usage limit reached")
            return True

    def check_quota(self, owner, key, increment=1, connection=None, **ctx):
        limits = {name: spec[0] for name, spec in DEFAULT_QUOTAS.items()}
        with (nullcontext(connection) if connection is not None else self.ledger._tx()) as con:
            if key == 'agents':
                rows = con.run("SELECT count(*) FROM platform_agents WHERE user_id=:o AND deleted_at IS NULL", o=owner)
            elif key == 'versions_per_agent':
                rows = con.run("SELECT count(*) FROM agent_versions WHERE agent_id=:a AND owner_id=:o AND debug=FALSE",
                               a=ctx.get('agent_id'), o=owner)
            elif key == 'sessions_per_agent':
                rows = con.run("SELECT count(*) FROM agent_sessions WHERE agent_id=:a AND owner_id=:o",
                               a=ctx.get('agent_id'), o=owner)
            elif key == 'turns_per_session':
                rows = con.run("SELECT count(*) FROM agent_turns WHERE session_id=:s",
                               s=ctx.get('session_id'))
            elif key == 'files_per_session':
                rows = con.run("SELECT count(*) FROM session_files WHERE session_id=:s AND deleted=FALSE",
                               s=ctx.get('session_id'))
            elif key == 'session_bytes':
                rows = con.run("SELECT COALESCE(SUM(bytes),0) FROM session_files WHERE session_id=:s AND deleted=FALSE",
                               s=ctx.get('session_id'))
            elif key == 'application_turns_per_minute':
                rows = con.run(
                    """SELECT count(*) FROM usage_events
                        WHERE application_id=:a AND kind='turn'
                          AND created_at > now() - interval '1 minute'""",
                    a=ctx.get('application_id'))
            elif key == 'project_files':
                rows = con.run(
                    """SELECT count(*) FROM active_project_files p
                        JOIN projects j ON j.id=p.project_id
                       WHERE j.owner_id=:o AND j.id=:p""",
                    o=owner, p=ctx.get('project_id'))
            elif key == 'project_bytes':
                rows = con.run(
                    """SELECT COALESCE(SUM(p.bytes),0) FROM active_project_files p
                        JOIN projects j ON j.id=p.project_id
                       WHERE j.owner_id=:o AND j.id=:p""",
                    o=owner, p=ctx.get('project_id'))
            elif key in ('mcp_turns_per_minute', 'a2a_turns_per_minute',
                         'agui_turns_per_minute'):
                rows = con.run(
                    """SELECT count(*) FROM audit_events
                        WHERE owner_id=:o AND action='endpoint.turn'
                          AND detail->>'protocol'=:p
                          AND created_at > now() - interval '1 minute'""",
                    o=owner, p=key.split('_')[0])
            else:
                return True
            override = con.run(
                """SELECT limit_value FROM owner_quotas
                    WHERE owner_id=:o AND key=:k""", o=owner, k=key)
            limit = int(override[0][0]) if override else limits[key]
            return int(rows[0][0]) + increment <= limit
