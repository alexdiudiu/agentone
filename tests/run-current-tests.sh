#!/bin/bash
# Local unit checks or explicitly selected PostgreSQL integration tests.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
cd "${here}/.."
mode="${1:-local}"
if [ "$#" -gt 1 ]; then
  echo "usage: $0 [local|postgres]" >&2
  exit 2
fi
case "$mode" in
  local)
    # An inherited live DSN must never enable DB tests during local checks.
    unset LEDGER_DSN
    selected=(
      tests/test_api_data_scope.py tests/test_batch_a_validation.py
      tests/test_egress_proxy.py tests/test_netd_boundaries.py
      tests/test_vpc_vm_identity.py tests/test_workload_credentials.py
      tests/test_task_ledger.py tests/test_phase1_recovery.py tests/test_cluster_resource_lifecycle.py
      tests/test_tool_gateway.py tests/test_tool_idempotency.py tests/test_tool_runtime.py tests/test_metrics.py tests/test_model_gateway.py
      tests/test_session_stream.py
      tests/test_memory_index.py tests/test_memory_engine.py
      tests/test_memory_retrieval.py tests/test_images.py tests/test_registry_token.py tests/test_container_pool.py
      tests/test_knowledge_index.py tests/test_v42_concurrency.py
      tests/test_principal.py tests/test_tenancy.py tests/test_tenant_members.py
      tests/test_v65_tenant_console.py tests/test_tenant_session.py
      tests/test_policy.py tests/test_policy_gate.py
      tests/test_loop_modes.py tests/test_loop_runtime.py tests/test_mcp_external.py tests/test_ops_mcp_schema.py
      tests/test_runtime_rekey_contract.py tests/test_pool_autoscaler.py
      tests/test_cube_pool_autoscaler.py tests/test_tenant_scheduler.py
      tests/test_usage_reconciliation.py tests/test_api_keepalive.py
      tests/test_approval_failure.py tests/test_turn_notifications.py
      tests/test_knowledge_parse.py tests/test_model_provider.py tests/test_limits.py
      tests/test_agent_templates_openapi.py tests/test_review_security.py
      tests/test_release_tickets_pg.py tests/test_v59_governance_pg.py tests/test_component_lifecycle_pg.py tests/test_sandbox_templates_pg.py tests/test_mcp_projection_pg.py tests/test_session_store_pg.py tests/test_sandbox_services_pg.py tests/test_mcp_builtin_pg.py
    )
    ;;
  postgres)
    if [ -z "${LEDGER_DSN:-}" ]; then
      echo "LEDGER_DSN must point to a dedicated *_test database; no DSN was printed" >&2
      exit 2
    fi
    # Each suite also queries current_database() and enforces *_test in code.
    # v64.4: includes every tests/*_pg.py plus the non-*_pg DB-dependent groups
    # (ledger/recovery/lifecycle/etc) that are not covered by *_pg.py alone.
    selected=(
      tests/test_task_ledger.py tests/test_phase1_recovery.py tests/test_cluster_resource_lifecycle.py
      tests/test_vpc_lifecycle.py tests/test_batch_a_product.py tests/test_batch_c_capabilities.py
      tests/test_v42_concurrency.py tests/test_memory_retrieval.py tests/test_images.py tests/test_registry_token.py tests/test_container_pool.py
      tests/test_cube_pool_autoscale_pg.py tests/test_tenant_scheduler_pg.py
      tests/test_usage_reconciliation_pg.py
      tests/test_tenant_members.py
      tests/test_review_pg.py tests/test_admission_pg.py tests/test_tool_center_pg.py
      tests/test_release_tickets_pg.py tests/test_v59_governance_pg.py tests/test_component_lifecycle_pg.py tests/test_sandbox_templates_pg.py tests/test_mcp_projection_pg.py
      tests/test_identity_pg.py tests/test_mcp_builtin_pg.py tests/test_memory_instances_pg.py
      tests/test_sandbox_services_pg.py tests/test_service_bindings_pg.py tests/test_session_store_pg.py
      tests/test_batch_service_revisions.py
      tests/test_v65_multitenant_pg.py tests/test_v65_endtoend_pg.py
      tests/test_policy_pg.py tests/test_loop_policy_pg.py tests/test_loop_budget_pg.py
    )
    ;;
  *)
    echo "usage: $0 [local|postgres]" >&2
    exit 2
    ;;
esac
export PYTHONPATH="${PWD}${PYTHONPATH:+:${PYTHONPATH}}"
exec "${PYTHON:-python3}" -m pytest -q "${selected[@]}"
