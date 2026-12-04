"""Client for customer-registered external MCP servers (Streamable HTTP).

Only http(s) URLs pass an SSRF gate; tools are discovered in one JSON-RPC
session and calls are bounded.  Authentication headers are supplied by the
caller (decrypted from the catalog row); they are never logged.
"""
import http.client
import ipaddress
import json
import socket
import ssl
import urllib.error
import urllib.parse

MAX_RESPONSE_BYTES = 1024 * 1024
PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 15
BLOCKED_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "::1/128",
    "fc00::/7", "fe80::/10",
))


class MCPExternalError(RuntimeError):
    pass


def _allowlist():
    from . import config
    return tuple(item.strip().lower() for item in config.MCP_EGRESS_ALLOW
                 if item.strip())


def _allow_entry(item):
    """Return (host, port-or-None) for a configured allowlist entry."""
    raw = str(item or "").strip().lower().rstrip("/")
    if "://" in raw:
        parts = urllib.parse.urlsplit(raw)
        return (parts.hostname or "", parts.port or
                (443 if parts.scheme == "https" else 80))
    if raw.startswith("[") and "]" in raw:
        host, _, rest = raw[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        return (host, int(port) if port else None)
    if raw.count(":") == 1:
        host, port = raw.rsplit(":", 1)
        if port.isdigit():
            return (host, int(port))
    return (raw, None)


def _allowed(hostname, port, allowlist):
    host = str(hostname or "").lower().rstrip(".")
    for item in allowlist:
        allowed_host, allowed_port = _allow_entry(item)
        if allowed_host != host:
            continue
        if allowed_port is None:
            # A bare host is only valid for the scheme default ports; a
            # non-default port must be named explicitly.
            if int(port) in (80, 443):
                return True
            continue
        if int(allowed_port) == int(port):
            return True
    return False


def _blocked(address):
    ip = ipaddress.ip_address(address)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if any(ip in network for network in BLOCKED_NETWORKS):
        return True
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified
            or not ip.is_global)


def _resolve_target(url):
    """Validate a URL and return (parts, port, pinned_addresses).

    DNS is resolved at request time. Every resolved address must pass the
    egress policy; the connection is later pinned to one of these addresses so
    a second DNS answer cannot silently redirect it.
    """
    raw = str(url or "").strip()
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise MCPExternalError("MCP URL must be http(s) with a host")
    if parts.username or parts.password:
        raise MCPExternalError("MCP URL must not embed credentials")
    host = parts.hostname
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise MCPExternalError("MCP URL has an invalid port") from None
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise MCPExternalError("MCP host cannot be resolved")
    addresses = []
    for info in infos:
        address = info[4][0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise MCPExternalError("MCP host cannot be resolved")
    allow = _allowed(host, port, _allowlist())
    for address in addresses:
        try:
            blocked = _blocked(address)
        except ValueError:
            raise MCPExternalError("MCP host resolved to an invalid address")
        if blocked and not allow:
            raise MCPExternalError(
                "MCP URL resolves to a private address; add exact "
                "host:port to AGENTONE_MCP_EGRESS_ALLOW if this is intentional")
    return parts, port, addresses


def validate_url(url):
    """Reject non-http(s), credentialed and private-network targets."""
    _resolve_target(url)
    return str(url or "").strip()


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, pinned_ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = socket.create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, pinned_ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip

    def connect(self):
        sock = socket.create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(
            sock, server_hostname=self.host)


def _http_request(url, headers, body, timeout):
    """POST with request-time SSRF validation and a pinned DNS address.

    Redirects are deliberately not followed: following a 3xx could forward
    credentials to another origin. Callers must register the final URL.
    """
    parts, port, addresses = _resolve_target(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    context = ssl.create_default_context() if parts.scheme == "https" else None
    last_error = None
    for address in addresses:
        connection = None
        try:
            if parts.scheme == "https":
                connection = _PinnedHTTPSConnection(
                    parts.hostname, port, address, timeout, context)
            else:
                connection = _PinnedHTTPConnection(
                    parts.hostname, port, address, timeout)
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            response_headers = {key.lower(): value
                                for key, value in response.getheaders()}
            if status in (301, 302, 303, 307, 308):
                raise MCPExternalError("MCP redirects are not allowed")
            if status >= 400:
                raise MCPExternalError("MCP HTTP %s" % status)
            return status, response_headers, raw
        except MCPExternalError:
            raise
        except (OSError, socket.timeout, ssl.SSLError) as exc:
            last_error = exc
        finally:
            if connection is not None:
                connection.close()
    raise MCPExternalError("MCP connection failed: %s" % last_error)


def post_bytes(url, headers, body, timeout=DEFAULT_TIMEOUT):
    """Shared safe POST used by MCP and notification webhooks."""
    status, response_headers, raw = _http_request(
        url, {"Content-Type": "application/json", **headers}, body, timeout)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise MCPExternalError("response too large")
    return status, response_headers, raw


def post_json(url, headers, payload, timeout=DEFAULT_TIMEOUT):
    body = json.dumps(payload, separators=(",", ":")).encode()
    return post_bytes(url, headers, body, timeout)


def _decode_response(raw, content_type):
    text = raw.decode("utf-8", "replace")
    if "text/event-stream" in (content_type or ""):
        messages = []
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                messages.append(json.loads(payload))
            except ValueError:
                continue
        if not messages:
            raise MCPExternalError("MCP SSE response had no JSON data")
        return messages[-1]
    try:
        return json.loads(text or "{}")
    except ValueError:
        raise MCPExternalError("MCP returned invalid JSON")


def _post(url, headers, payload, timeout, session=None):
    request_headers = {"Accept": "application/json, text/event-stream",
                       **headers}
    if session:
        request_headers["Mcp-Session-Id"] = session
    body = json.dumps(payload, separators=(",", ":")).encode()
    _status, response_headers, raw = _http_request(
        url, request_headers, body, timeout)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise MCPExternalError("MCP response too large")
    content_type = response_headers.get("content-type")
    new_session = response_headers.get("mcp-session-id")
    if not raw.strip():
        return None, new_session
    return _decode_response(raw, content_type), new_session


def _result(message, request_id):
    if message is None:
        raise MCPExternalError("MCP returned no response")
    if isinstance(message, list):
        message = next((item for item in message
                        if item.get("id") == request_id), message[-1])
    if message.get("error"):
        raise MCPExternalError("MCP error: %s" % (
            (message.get("error") or {}).get("message") or "unknown"))
    return message.get("result") or {}


def _session(url, headers, timeout):
    initialize, session = _post(url, headers, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                   "clientInfo": {"name": "agentone", "version": "0.1"}}},
        timeout)
    _result(initialize, 1)
    _post(url, headers, {"jsonrpc": "2.0",
                         "method": "notifications/initialized",
                         "params": {}}, timeout, session)
    return session


def fetch_catalog(url, headers, timeout=DEFAULT_TIMEOUT):
    timeout = max(3, min(60, int(timeout or DEFAULT_TIMEOUT)))
    session = _session(url, headers, timeout)
    listing, _ = _post(url, headers, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        timeout, session)
    tools = _result(listing, 2).get("tools") or []
    out = []
    for tool in tools:
        name = str(tool.get("name") or "")
        if not name or len(name) > 120:
            continue
        out.append({"name": name,
                    "description": str(tool.get("description") or "")[:1000],
                    "input_schema": tool.get("inputSchema") or
                    {"type": "object", "properties": {}}})
    if not out:
        raise MCPExternalError("MCP server exposes no tools")
    return out


def call_tool(url, headers, tool, arguments, timeout=DEFAULT_TIMEOUT):
    timeout = max(3, min(60, int(timeout or DEFAULT_TIMEOUT)))
    session = _session(url, headers, timeout)
    response, _ = _post(url, headers, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments or {}}},
        timeout, session)
    return _result(response, 3)
