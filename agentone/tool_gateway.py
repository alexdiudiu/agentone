"""Internal Tool Gateway (v58).

One place for the dispatch semantics shared by inline, remote and managed
tools.  This is deliberately not a user-facing gateway: instances, quotas and
tenant routing stay with the existing service admission layer.  The gateway
only answers four questions:

* which mode/version is being invoked;
* which execution policy applies (timeout, idle TTL, resources, allowlist);
* whether human approval is required;
* how the invocation is audited (one event shape for all three modes).

Inline tools still execute inside the Harness; remote tools still use the MCP
routes; managed tools still use the Tool Runtime.  They share this module for
policy, approval and audit so the Tool Center sees one call taxonomy.
"""
import re

from . import config

MODE_INLINE = "inline"
MODE_REMOTE = "remote"
MODE_MANAGED = "managed"
MODES = (MODE_INLINE, MODE_REMOTE, MODE_MANAGED)

AUDIT_EVENT = "tool.invoke"

_SIZE = re.compile(r"^[1-9][0-9]{0,5}(m|Mi|Gi|M|G)?$")
_HOST = re.compile(r"^[A-Za-z0-9*][A-Za-z0-9.*_-]{0,252}$")


class GatewayError(Exception):
    """Normalised tool error with a stable code for clients and audit."""

    def __init__(self, message, code="TOOL_GATEWAY_ERROR", status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _clamp_int(value, default, low, high):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def _size(value):
    value = str(value or "").strip()
    return value if _SIZE.match(value) else None


def _allow_hosts(network):
    """Return the effective browser allowlist, or None for platform default.

    A Tool Version can restrict the platform allowlist but never expand it:
    if the platform defines hosts, the effective list is the intersection.
    """
    raw = None
    if isinstance(network, dict):
        raw = network.get("allow_hosts", network.get("allowed_hosts"))
    if not isinstance(raw, (list, tuple)):
        return None
    hosts = []
    for item in raw:
        host = str(item or "").strip().lower().lstrip(".")
        if host and _HOST.match(host):
            hosts.append(host)
    platform = [str(x or "").strip().lower().lstrip(".")
                for x in (getattr(config, "BROWSER_ALLOW", None) or [])]
    if platform:
        hosts = [h for h in hosts
                 if any(h == p or h.endswith("." + p) for p in platform)]
    return sorted(set(hosts))


def resolve_policy(version, kind):
    """Effective execution policy for a tool version.

    ``kind`` is ``code`` or ``browser``.  Unknown/invalid fields fall back to
    platform defaults; values are clamped so a tenant cannot exceed the
    platform's own limits.
    """
    version = version or {}
    is_browser = str(kind or "") == "browser"
    default_timeout = (config.BROWSER_TOOL_TIMEOUT_SECONDS if is_browser
                       else config.CODE_TOOL_TIMEOUT_SECONDS)
    resources = version.get("resource_profile")
    if not isinstance(resources, dict):
        resources = {}
    network = version.get("network_policy")
    if not isinstance(network, dict):
        network = {}
    # The browser runtime enforces its own 120s ceiling; reflecting it here
    # keeps the policy and the actual execution window honest.
    high_timeout = 120 if is_browser else 3600
    default_memory = "1Gi" if is_browser else "512Mi"
    default_request = "256Mi" if is_browser else "64Mi"
    return {
        "mode": version.get("execution_mode") or MODE_MANAGED,
        "tool_version_id": version.get("id"),
        "timeout_seconds": _clamp_int(
            version.get("timeout_seconds"), default_timeout, 3, high_timeout),
        "idle_ttl_seconds": _clamp_int(
            version.get("idle_ttl_seconds"), 0, 0, 86400),
        "memory_limit": _size(resources.get("memory_limit")) or default_memory,
        "memory_request": (_size(resources.get("memory_request"))
                           or default_request),
        "cpu_limit": _size(resources.get("cpu_limit")) or "1",
        "cpu_request": _size(resources.get("cpu_request")) or "100m",
        "allow_hosts": _allow_hosts(network) if is_browser else None,
        "approval_required": bool(version.get("approval_required")),
    }


def http_timeout(policy, floor=0):
    """Socket timeout that leaves room for the tool's own deadline."""
    return max(floor, int(policy.get("timeout_seconds") or 60) + 30)


def approval_required(agent_capabilities, kind, policy=None):
    """Human approval is required if either the Agent or Tool Version asks."""
    alias = ("browser" if str(kind or "") in ("browser", "browser_tool")
             else "code")
    agent = (((agent_capabilities or {}).get("approval") or {})
             .get("tools") or {}).get(alias)
    return bool(agent or (policy or {}).get("approval_required"))


def audit(product, owner, *, tool_kind, mode, state, tool_version_id=None,
          invocation_id=None, duration_ms=0, input_bytes=0, outputs=0,
          action=None, error=None, code=None, application_id=None,
          end_user_id=None, actor="workload"):
    """Emit the unified ``tool.invoke`` audit event.

    Legacy per-kind events may remain during the compatibility window, but
    this event is the one the Tool Center and operations queries consume.
    """
    detail = {
        "tool_kind": str(tool_kind or ""),
        "mode": str(mode or ""),
        "state": str(state or ""),
        "duration_ms": int(duration_ms or 0),
        "input_bytes": int(input_bytes or 0),
        "outputs": int(outputs or 0),
    }
    if tool_version_id:
        detail["tool_version_id"] = tool_version_id
    if invocation_id:
        detail["invocation_id"] = invocation_id
    if action:
        detail["action"] = str(action)
    if error:
        detail["error"] = str(error)[:300]
    if code:
        detail["code"] = str(code)
    resource = ("invocation:" + invocation_id if invocation_id
                else "tool:" + str(tool_kind or "unknown"))
    product.audit(owner, actor, AUDIT_EVENT, resource, detail,
                  application_id=application_id, end_user_id=end_user_id)
