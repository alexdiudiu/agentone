"""Tenant model connections and envelope encryption.

The API never returns a provider key.  Connections are owner-scoped; the
runtime resolves a connection by id and the gateway decrypts it in-process.
"""
import base64
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import config

PROVIDERS = ("anthropic", "openai")


class ModelGatewayError(ValueError):
    pass


def _fernet():
    from cryptography.fernet import Fernet
    raw = config.MODEL_KEK
    if not raw:
        raise ModelGatewayError("model gateway KEK is not configured")
    try:
        return Fernet(raw.encode())
    except Exception:
        # Accept an arbitrary high-entropy passphrase by deriving a key.
        digest = hashlib.sha256(raw.encode()).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt(secret):
    if not secret:
        raise ModelGatewayError("api_key required")
    return _fernet().encrypt(secret.encode()).decode()


def _decrypt(ciphertext):
    if not ciphertext:
        raise ModelGatewayError("connection has no stored key")
    return _fernet().decrypt(ciphertext.encode()).decode()


def _validate_url(base_url):
    parsed = urllib.parse.urlsplit(str(base_url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ModelGatewayError("base_url must be http(s) with a host")
    if parsed.hostname in ("169.254.169.254", "metadata.google.internal"):
        raise ModelGatewayError("base_url host is not allowed")
    return base_url.rstrip("/")


def _clean(value, limit=200):
    value = str(value or "").strip()
    if not value or len(value) > limit:
        raise ModelGatewayError("value required and bounded")
    return value


def create(ledger, owner, name, provider, base_url, model, api_key):
    provider = str(provider or "anthropic")
    if provider not in PROVIDERS:
        raise ModelGatewayError("provider must be anthropic|openai")
    name = _clean(name, 120)
    model = _clean(model, 160)
    base_url = _validate_url(_clean(base_url, 500))
    ciphertext = _encrypt(_clean(api_key, 4000))
    cid = str(uuid.uuid4())
    with ledger._tx() as con:
        con.run(
            """INSERT INTO model_connections(
                   id,owner_id,name,base_url,model,secret_ref,provider,
                   secret_ciphertext,state)
               VALUES(:i,:o,:n,:b,:m,'fernet',:p,:c,'ACTIVE')""",
            i=cid, o=owner, n=name, b=base_url, m=model, p=provider,
            c=ciphertext)
    return {'id': cid, 'name': name, 'provider': provider,
            'base_url': base_url, 'model': model, 'state': 'ACTIVE',
            'has_key': True}


def list_connections(ledger, owner):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,created_at,
                      last_tested_at,last_test_error
                 FROM model_connections
                WHERE owner_id=:o AND state!='DELETED'
             ORDER BY created_at DESC""", o=owner)
        return [{'id': r[0], 'name': r[1], 'provider': r[2],
                 'base_url': r[3], 'model': r[4], 'state': r[5],
                 'created_at': r[6], 'last_tested_at': r[7],
                 'last_test_error': r[8], 'has_key': True} for r in rows]


def get(ledger, owner, connection_id, with_secret=False):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,secret_ciphertext,
                      created_at,last_tested_at,last_test_error
                 FROM model_connections
                WHERE id=:i AND owner_id=:o AND state='ACTIVE'""",
            i=connection_id, o=owner)
        if not rows:
            return None
        r = rows[0]
        result = {'id': r[0], 'name': r[1], 'provider': r[2],
                  'base_url': r[3], 'model': r[4], 'state': r[5],
                  'created_at': r[7], 'last_tested_at': r[8],
                  'last_test_error': r[9], 'has_key': True}
        if with_secret:
            result['api_key'] = _decrypt(r[6])
        return result


def update(ledger, owner, connection_id, **fields):
    allowed = {'name', 'provider', 'base_url', 'model', 'api_key', 'state'}
    unknown = set(fields) - allowed
    if unknown:
        raise ModelGatewayError("unknown fields: %s" % ','.join(sorted(unknown)))
    sets, params = [], {'i': connection_id, 'o': owner}
    if 'name' in fields:
        sets.append("name=:n")
        params['n'] = _clean(fields['name'], 120)
    if 'provider' in fields:
        if fields['provider'] not in PROVIDERS:
            raise ModelGatewayError("provider must be anthropic|openai")
        sets.append("provider=:p")
        params['p'] = fields['provider']
    if 'base_url' in fields:
        sets.append("base_url=:b")
        params['b'] = _validate_url(_clean(fields['base_url'], 500))
    if 'model' in fields:
        sets.append("model=:m")
        params['m'] = _clean(fields['model'], 160)
    if 'api_key' in fields:
        sets.append("secret_ciphertext=:c")
        params['c'] = _encrypt(_clean(fields['api_key'], 4000))
    if 'state' in fields:
        if fields['state'] not in ('ACTIVE', 'DISABLED', 'DELETED'):
            raise ModelGatewayError("invalid state")
        sets.append("state=:s")
        params['s'] = fields['state']
    if not sets:
        raise ModelGatewayError("no changes")
    with ledger._tx() as con:
        rows = con.run(
            "UPDATE model_connections SET %s, updated_at=now() "
            "WHERE id=:i AND owner_id=:o AND state!='DELETED' RETURNING id"
            % ", ".join(sets), **params)
        if not rows:
            raise ModelGatewayError("connection not found")
    return get(ledger, owner, connection_id)


def delete(ledger, owner, connection_id):
    update(ledger, owner, connection_id, state='DELETED')
    return {'id': connection_id, 'state': 'DELETED'}


def resolve(ledger, owner, connection_id):
    return get(ledger, owner, connection_id, with_secret=True)


def _probe(connection):
    """One minimal provider call; returns latency or raises."""
    base = connection['base_url'].rstrip('/')
    provider = connection['provider']
    if provider == 'openai':
        url = base + '/v1/chat/completions'
        body = {'model': connection['model'], 'max_tokens': 1,
                'messages': [{'role': 'user', 'content': 'ping'}]}
        headers = {'Content-Type': 'application/json',
                   'Authorization': 'Bearer ' + connection['api_key']}
    else:
        url = base + '/v1/messages'
        body = {'model': connection['model'], 'max_tokens': 1,
                'messages': [{'role': 'user', 'content': 'ping'}]}
        headers = {'Content-Type': 'application/json',
                   'x-api-key': connection['api_key'],
                   'anthropic-version': '2023-06-01'}
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 method='POST', headers=headers)
    started = time.time()
    try:
        with urllib.request.urlopen(
                req, timeout=config.MODEL_CONNECT_TIMEOUT_SECONDS) as response:
            response.read(4000)
    except urllib.error.HTTPError as exc:
        raise ModelGatewayError('provider HTTP %s' % exc.code) from None
    except Exception:
        raise ModelGatewayError('provider network error') from None
    return round(time.time() - started, 3)


def test(ledger, owner, connection_id):
    connection = resolve(ledger, owner, connection_id)
    if not connection:
        raise ModelGatewayError('connection not found')
    try:
        seconds = _probe(connection)
        error = None
    except ModelGatewayError as exc:
        seconds, error = None, str(exc)
    with ledger._tx() as con:
        con.run("""UPDATE model_connections SET last_tested_at=now(),
                   last_test_error=:e, updated_at=now()
                   WHERE id=:i AND owner_id=:o""",
                e=error, i=connection_id, o=owner)
    if error:
        raise ModelGatewayError(error)
    return {'ok': True, 'latency_ms': int(seconds * 1000)}
