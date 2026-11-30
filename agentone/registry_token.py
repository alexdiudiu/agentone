"""Registry v2 token auth: per-repository scoped RS256 JWTs."""
import base64
import json
import secrets
import time

from .images import ImageError


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def parse_scope(value):
    parts = str(value or "").split(":")
    if len(parts) != 3 or parts[0] != "repository" or not parts[1]:
        raise ImageError("invalid registry scope")
    actions = [a for a in parts[2].split(",") if a]
    if not actions or any(a not in ("pull", "push") for a in actions):
        raise ImageError("invalid registry actions")
    return {"type": "repository", "name": parts[1], "actions": actions}


def authorize_scopes(store, username, password, scopes):
    """Verify the basic credential and require the account's own repository."""
    account = store.verify_registry_account(username, password)
    access = []
    for raw in scopes or []:
        scope = parse_scope(raw)
        repo = store.repository_by_namespace(scope["name"])
        if not repo or repo["id"] != account["repository_id"]:
            raise ImageError("registry scope denied for this account")
        allowed = [a for a in scope["actions"] if a in account["actions"]]
        if len(allowed) != len(scope["actions"]):
            raise ImageError("registry action not granted")
        access.append({"type": "repository", "name": scope["name"],
                       "actions": allowed})
    return account, access


def _sign(claims, key_path):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    header = {"alg": "RS256", "typ": "JWT", "kid": "agentone-registry"}
    signing_input = (_b64(json.dumps(header, separators=(",", ":")).encode())
                     + "." +
                     _b64(json.dumps(claims, sort_keys=True,
                                     separators=(",", ":")).encode()))
    with open(key_path, "rb") as source:
        key = serialization.load_pem_private_key(source.read(), password=None)
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(),
                         hashes.SHA256())
    return signing_input + "." + _b64(signature)


def verify_token(token, cert_path):
    """Verification helper for tests and registry-side simulation."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    try:
        header, payload, signature = token.split(".")
        with open(cert_path, "rb") as source:
            cert = x509.load_pem_x509_certificate(source.read())
        cert.public_key().verify(_unb64(signature),
                                 (header + "." + payload).encode(),
                                 padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(_unb64(payload))
    except Exception:
        return None
    if float(claims.get("exp") or 0) <= time.time():
        return None
    return claims


def issue_token(store, username, password, scopes, service, key_path,
                issuer="agentone-registry", ttl=300):
    if not key_path:
        raise ImageError("registry token signing key is not configured")
    account, access = authorize_scopes(store, username, password, scopes)
    now = int(time.time())
    claims = {"iss": issuer, "sub": username, "aud": service,
              "iat": now, "nbf": now - 1, "exp": now + max(60, int(ttl)),
              "jti": secrets.token_hex(16), "access": access}
    return _sign(claims, key_path), claims
