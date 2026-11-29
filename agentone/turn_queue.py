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


def enqueue_turn(ledger, product, agent, session, turn_id,
                 request_id=None, actor="system"):
    existing = product.get_turn(turn_id)
    if existing and existing.get("job_id"):
        return existing["job_id"]
    owner = session["owner_id"] if session.get("owner_id") else None
    owner = owner or existing["owner_id"]
    version = product.get_version(owner, session["version_id"])
    if not version:
        raise ProductError("session version missing")
    if not product.check_quota(owner, "turns_per_session",
                               session_id=session["id"]):
        raise ProductError("turn quota exceeded")
    byo_image = version.get("mode") == "byo_image"
    payload = {
        "kind": "byo_image_turn" if byo_image else "agent_turn",
        "agent_id": agent["id"],
        "session_id": session["id"],
        "turn_id": turn_id,
        "version_id": version["id"],
        "runtime_kind": version["runtime_kind"],
        "application_id": session.get("application_id"),
        "end_user_id": session.get("end_user_id"),
        "data_prefix": session_prefix(
            agent["id"], session["id"], session.get("application_id"),
            session.get("end_user_id")) + "/",
    }
    if request_id:
        payload["request_id"] = request_id
    payload["deadline_at"] = int(time.time()) + config.TASK_TIMEOUT_SECONDS
    if version["mode"] == "configured":
        timeout = normalize_loop(
            (version.get("capabilities") or {}).get("loop")).get("timeout_seconds")
        if timeout is not None:
            payload["hard_deadline_at"] = int(
                time.time()) + min(timeout, config.TASK_TIMEOUT_SECONDS)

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
    elif version["runtime_kind"] == "container":
        payload["image"] = config.AGENT_IMAGE
    else:
        if version["runtime_kind"] == "cube" and spec.get("template"):
            payload["template"] = spec["template"]
        if version["runtime_kind"] == "vm" and spec.get("image"):
            payload["image"] = spec["image"]
    job_id = ledger.enqueue("agent_turn", payload,
                            idempotency_key=turn_id, tenant=owner)
    product.attach_turn_job(turn_id, job_id)
    product.create_execution({"id": turn_id}, job_id,
                             version["runtime_kind"], version["id"])
    product.record_usage(owner, "turn", 1, "turn",
                         agent_id=agent["id"], session_id=session["id"],
                         execution_id=job_id,
                         application_id=session.get("application_id"),
                         end_user_id=session.get("end_user_id"))
    product.audit(owner, actor, "turn.enqueue", "turn:" + turn_id,
                  {"job": job_id},
                  application_id=session.get("application_id"),
                  end_user_id=session.get("end_user_id"))
    return job_id
