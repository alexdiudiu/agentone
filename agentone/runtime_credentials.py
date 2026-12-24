"""Runtime credential claims shared by launch, recovery delivery and guests.

Every temporary data credential is bound to the ledger job, current fence and
the same tenant/application/end-user/service scope the turn started with.
Recovery delivery never invents a wider scope: it reissues the same claims for
the current fence after the runtime identity has been confirmed.
"""
import base64
import hashlib
import hmac

from . import config
from . import workload_token

REKEY_DOMAIN = b"agentone/runtime-rekey/v1"


def tenant_id(job):
    """RLS tenant identifier used to bind tokens and runtime proofs."""
    return (job or {}).get("tenant_id") or (job or {}).get("tenant") or config.TENANT_ID


def issue_token(job, payload, fence=None):
    """Return a workload token for ``job``/``payload`` at the given fence."""
    payload = payload or {}
    if payload.get("kind") in ("code_tool", "browser_tool"):
        # Tool sandboxes never receive a platform data credential.
        return None
    agent_id = payload.get("agent_id")
    if not agent_id or not config.WORKLOAD_KEY:
        return None
    prefix = payload.get("data_prefix") or ("agents/%s/" % agent_id)
    if fence is None:
        fence = job.get("fence_token")
    return workload_token.issue(
        config.WORKLOAD_KEY, job["tenant"], agent_id, job["id"],
        ttl=config.WORKLOAD_TOKEN_TTL, prefixes=[prefix],
        resources=("objects", "files", "tools"),
        application_id=payload.get("application_id"),
        end_user_id=payload.get("end_user_id"),
        fence=fence, identity_id=payload.get("identity_id"),
        service_id=payload.get("deployment_id"),
        tenant_id=job.get("tenant_id"))


def data_env(job, payload):
    """Data API environment for a freshly launched guest."""
    payload = payload or {}
    token = issue_token(job, payload)
    if not token:
        return {}
    prefix = payload.get("data_prefix") or ("agents/%s/" % payload.get("agent_id"))
    url = (config.DATA_API_URL_MICROVM
           if payload.get("runtime_kind") == "cube" else config.DATA_API_URL)
    return {"data_token": token, "data_prefix": prefix, "data_url": url}


def runtime_proof(tenant_id, job_id, runtime_ref):
    """Per-runtime bootstrap proof for the VM guest rekey channel.

    Derived from the server key and bound to the ledger tenant, job and
    runtime reference.  It is not a data bearer token and is only accepted by
    the rekey endpoint for the matching live job.
    """
    key = config.WORKLOAD_KEY
    if not key or not tenant_id or not job_id or not runtime_ref:
        return ""
    message = b"\n".join([
        REKEY_DOMAIN, str(tenant_id).encode(), str(job_id).encode(),
        str(runtime_ref).encode()])
    raw = hmac.new(key.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def verify_runtime_proof(value, tenant_id, job_id, runtime_ref):
    expected = runtime_proof(tenant_id, job_id, runtime_ref)
    return bool(expected and value and hmac.compare_digest(str(value), expected))
