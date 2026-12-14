"""Short-lived workload credentials for agent tasks.

A task gets a token bound to (tenant, agent, resource prefixes, expiry).  It
can only touch the platform data API inside those prefixes; it cannot list,
enqueue tasks, or manage VPCs.  Tokens are HMAC-signed with a server-side key,
so no database round-trip (and no user token) is needed inside a workload.
"""
import base64
import hashlib
import hmac
import json
import time
import urllib.parse


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(key, payload):
    raw = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return raw + "." + sig


def issue(key, tenant, agent_id, job_id, ttl=None, prefixes=None,
          resources=("objects", "files"), application_id=None,
          end_user_id=None, fence=None, identity_id=None, service_id=None,
          scopes=None, tenant_id=None):
    if not key:
        raise ValueError("workload token key is not configured")
    if not job_id:
        raise ValueError("workload token requires a job id")
    if ttl is None:
        ttl = 900
    payload = {
        "k": "workload",
        "t": tenant,
        "a": agent_id,
        "j": job_id,
        "p": list(prefixes or ["agents/%s/" % agent_id]),
        "r": list(resources),
        "exp": int(time.time()) + int(ttl),
        "iat": int(time.time()),
    }
    if tenant_id:
        payload["tenant_id"] = tenant_id
    if application_id:
        payload["app"] = application_id
    if end_user_id:
        payload["eu"] = end_user_id
    if fence is not None:
        payload["fence"] = str(fence)
    if identity_id:
        payload["sid"] = str(identity_id)
    if service_id:
        payload["svc"] = str(service_id)
    if scopes:
        payload["sc"] = list(scopes)
    return sign(key, payload)


def verify(key, token):
    """Return the verified payload, or None.  Never raises on bad input."""
    if not key or not token or "." not in token:
        return None
    raw, _, sig = token.rpartition(".")
    expected = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_unb64(raw))
    except Exception:
        return None
    if payload.get("k") != "workload":
        return None
    if int(payload.get("exp") or 0) <= int(time.time()):
        return None
    if not payload.get("t") or not payload.get("a") or not payload.get("j"):
        return None
    if not payload.get("p") or not payload.get("r"):
        return None
    return payload


TERMINAL_STATES = ("SUCCEEDED", "FAILED", "CANCELLED")


def active(ledger_get, payload):
    """A credential is only usable while its job is still executing."""
    job = ledger_get(payload.get("j") or "")
    return bool(job) and job.get("state") not in TERMINAL_STATES


def normalize_path(value, allow_empty=False):
    """Decode and canonicalize a data API path; reject traversal/ambiguity."""
    raw = urllib.parse.unquote(str(value or ""))
    if "\x00" in raw or "\\" in raw:
        raise ValueError("invalid path")
    raw = raw.lstrip("/")
    if raw == "":
        if allow_empty:
            return ""
        raise ValueError("path required")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid path")
    return "/".join(parts)


def normalize_key(value):
    """Object keys may contain slashes, but not traversal or control bytes."""
    raw = urllib.parse.unquote(str(value or ""))
    if "\x00" in raw or "\\" in raw:
        raise ValueError("invalid key")
    raw = raw.lstrip("/")
    if not raw:
        raise ValueError("key required")
    if any(part == ".." for part in raw.split("/")):
        raise ValueError("invalid key")
    return raw


def allows(payload, resource, path):
    """Prefix-level authorization with a directory boundary.

    A prefix never authorizes a sibling that merely shares a string prefix
    (``agents/a`` must not cover ``agents/ab``).
    """
    if resource not in (payload.get("r") or []):
        return False
    if not path:
        return False
    for prefix in payload.get("p") or []:
        root = prefix.rstrip("/")
        if path == root or path.startswith(root + "/"):
            return True
    return False
