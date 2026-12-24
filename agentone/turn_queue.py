"""Shared turn enqueue: used by the API and automatic safe-point resume."""
import json
import time

from . import config
from .capabilities import normalize_loop
from .lifecycle import LifecycleError as ProductError


def session_prefix(agent_id, session_id, application_id=None, end_user_id=None):
    if application_id and end_user_id:
        return ("apps/%s/users/%s/agents/%s/sessions/%s"
                % (application_id, end_user_id, agent_id, session_id))
    if application_id or end_user_id:
        raise ProductError("application session requires app and end user")
    return "agents/%s/sessions/%s" % (agent_id, session_id)


def _record_turn_usage(product, owner, agent_id, session_id, execution_id,
                       application_id, end_user_id, tenant_id, turn_id):
    product.record_usage(
        owner, "turn", 1, "turn", agent_id=agent_id, session_id=session_id,
        execution_id=execution_id, application_id=application_id,
        end_user_id=end_user_id, tenant_id=tenant_id,
        event_key="turn:" + turn_id, dedupe_execution=True)


def enqueue_turn(ledger, product, agent, session, turn_id,
                 request_id=None, actor="system"):
    existing = product.get_turn(turn_id)
    if existing and existing.get("job_id"):
        # A crash after attach_turn_job/create_execution but before the usage
        # write must not leave the turn unbilled; concurrent/replayed calls
        # converge on the same turn:<turn_id> event key and legacy rows with
        # NULL event_key are matched by execution_id instead of duplicated.
        _record_turn_usage(
            product, existing["owner_id"],
            existing.get("agent_id") or session.get("agent_id") or (agent or {}).get("id"),
            existing.get("session_id") or session.get("id"),
            existing["job_id"],
            existing.get("application_id") or session.get("application_id"),
            existing.get("end_user_id") or session.get("end_user_id"),
            session.get("tenant_id"), turn_id)
        return existing["job_id"]
    owner = session["owner_id"] if session.get("owner_id") else None
    owner = owner or existing["owner_id"]
    version = product.get_version(owner, session["version_id"])
    if not version:
        raise ProductError("session version missing")
    # A session pins the service revision it was created against.  Use that
    # revision's runtime configuration as the single source of truth for the
    # effective runtime kind / image / network etc., so a publish or edit
    # after session creation never changes how the old session is scheduled.
    # (Previously this read the deployment's *current* generation config and
    # the raw agent-version runtime kind, which drifted after release.)
    runtime_cfg = _session_runtime_config(product, session)
    effective_kind = runtime_cfg.get("runtime_kind") or version["runtime_kind"] or "container"
    byo_image = version.get("mode") == "byo_image"
    payload = {
        "kind": "byo_image_turn" if byo_image else "agent_turn",
        "agent_id": agent["id"],
        "session_id": session["id"],
        "deployment_id": session.get("deployment_id"),
        "identity_id": session.get("identity_id"),
        "turn_id": turn_id,
        "version_id": version["id"],
        "runtime_kind": effective_kind,
        "application_id": session.get("application_id"),
        "end_user_id": session.get("end_user_id"),
        "data_prefix": session_prefix(
            agent["id"], session["id"], session.get("application_id"),
            session.get("end_user_id")) + "/",
    }
    if request_id:
        payload["request_id"] = request_id
    payload["runtime_config"] = runtime_cfg
    pool_profile = (runtime_cfg.get("pool") or {}).get("profile", "default")
    if pool_profile and isinstance(pool_profile, str):
        payload["pool_profile"] = pool_profile[:64]
    if runtime_cfg.get("session_affinity") and session.get("id"):
        payload["affinity_session"] = session["id"]
    max_seconds = ((runtime_cfg.get("lifecycle") or {}).get("max_seconds"))
    budget = int(max_seconds) if max_seconds else config.TASK_TIMEOUT_SECONDS
    payload["deadline_at"] = int(time.time()) + min(config.TASK_TIMEOUT_SECONDS, budget)
    if version["mode"] == "configured":
        timeout = normalize_loop(
            (version.get("capabilities") or {}).get("loop")).get("timeout_seconds")
        if timeout is not None:
            payload["hard_deadline_at"] = int(
                time.time()) + min(timeout, config.TASK_TIMEOUT_SECONDS, budget)
    elif max_seconds:
        payload["hard_deadline_at"] = int(time.time()) + budget
    if existing and existing.get("resume_of"):
        from . import loop_budget

        source = product.get_turn(existing["resume_of"])
        if source and source.get("job_id"):
            deadline = loop_budget.deadline(ledger, source["job_id"])
            if deadline is not None:
                payload["hard_deadline_at"] = min(
                    payload.get("hard_deadline_at", int(deadline)), int(deadline))

    spec = agent.get("spec") or {}
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            spec = {}
    if spec.get("vpc_id"):
        payload["vpc_id"] = spec["vpc_id"]
    if byo_image:
        payload["image"] = version.get("image_ref")
        payload["image_digest"] = version.get("image_digest")
    elif effective_kind == "container":
        payload["image"] = config.AGENT_IMAGE
    else:
        # For cube/vm the runtime image/template comes from the pinned
        # service revision first, falling back to the agent spec.
        if effective_kind == "cube":
            template = runtime_cfg.get("template") or spec.get("template")
            if template:
                payload["template"] = template
        if effective_kind == "vm":
            image = runtime_cfg.get("image_ref") or spec.get("image")
            if image:
                payload["image"] = image
            digest = runtime_cfg.get("image_digest") or version.get("image_digest")
            if digest:
                payload["image_digest"] = digest
    job_id = ledger.enqueue("agent_turn", payload,
                            idempotency_key=turn_id, tenant=owner)
    product.attach_turn_job(turn_id, job_id)
    product.create_execution({"id": turn_id}, job_id,
                             effective_kind, version["id"])
    _record_turn_usage(
        product, owner, agent["id"], session["id"], job_id,
        session.get("application_id"), session.get("end_user_id"),
        session.get("tenant_id"), turn_id)
    product.audit(owner, actor, "turn.enqueue", "turn:" + turn_id,
                  {"job": job_id},
                  application_id=session.get("application_id"),
                  end_user_id=session.get("end_user_id"))
    return job_id


def _session_runtime_config(product, session):
    """Runtime config of the session's pinned service revision.

    Falls back to the deployment's current revision config for legacy
    sessions (create_session before service_revision_id pinning), then to an
    empty dict.  Never uses the deployment's *current* config when the
    session has a pinned revision.
    """
    cfg = session.get("runtime_config")
    if isinstance(cfg, dict) and cfg:
        return cfg
    deployment_id = session.get("deployment_id")
    if deployment_id:
        try:
            cfg = product.deployment_runtime_config(deployment_id)
        except Exception:
            cfg = {}
        if isinstance(cfg, dict) and cfg:
            return cfg
    return {}
