"""Tenant model connections and envelope encryption.

The API never returns a provider key.  Connections are owner-scoped; the
runtime resolves a connection by id and the gateway decrypts it in-process.
"""
import base64
import hashlib
import json
import math
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid

from . import config, model
from .lifecycle import lock_owner

PROVIDERS = {"chat": ("anthropic", "openai"), "embedding": ("ollama", "openai")}
OLLAMA_ORIGIN = "http://agentone-embedder.agentone-ai.svc.cluster.local:11434"


class ModelGatewayError(ValueError):
    pass


class ModelConnectionInUse(ModelGatewayError):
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
    try:
        parsed = urllib.parse.urlsplit(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc.lower()}"
        allowed = origin in (config.MODEL_LOCAL_ORIGIN, OLLAMA_ORIGIN) or (
            parsed.scheme == "https" and origin in config.MODEL_ALLOWED_ORIGINS)
        if (not allowed or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or parsed.path.rstrip("/") not in ("", "/v1")):
            raise ModelGatewayError("model origin is not approved")
    except ValueError as exc:
        raise ModelGatewayError("model origin is not approved") from exc
    return origin


def _validate_connection(kind, provider, base_url, has_key):
    if not isinstance(kind, str) or kind not in PROVIDERS or provider not in PROVIDERS[kind]:
        raise ModelGatewayError("provider unsupported for this model type")
    if provider == "ollama":
        if base_url != OLLAMA_ORIGIN or has_key:
            raise ModelGatewayError("Ollama requires the internal Embedder address without a Key")
    elif base_url == OLLAMA_ORIGIN:
        raise ModelGatewayError("internal Embedder requires provider ollama")
    elif not has_key and not (provider == "openai" and base_url == config.MODEL_LOCAL_ORIGIN):
        raise ModelGatewayError("api_key required for this connection")


def _clean(value, limit=200):
    value = str(value or "").strip()
    if not value or len(value) > limit:
        raise ModelGatewayError("value required and bounded")
    return value


def create(ledger, owner, name, provider, base_url, model, api_key, *,
           model_kind="chat", embedding_dimensions=None):
    provider = str(provider or "anthropic")
    if model_kind == "embedding":
        if type(embedding_dimensions) is not int or not 1 <= embedding_dimensions <= 8192:
            raise ModelGatewayError("embedding_dimensions must be an integer from 1 to 8192")
    elif embedding_dimensions is not None:
        raise ModelGatewayError("embedding_dimensions only applies to embedding models")
    name = _clean(name, 120)
    model = _clean(model, 160)
    base_url = _validate_url(_clean(base_url, 500))
    _validate_connection(model_kind, provider, base_url, bool(api_key))
    ciphertext = _encrypt(_clean(api_key, 4000)) if api_key else None
    cid = str(uuid.uuid4())
    with ledger._tx() as con:
        con.run(
            """INSERT INTO model_connections(
                   tenant_id,id,owner_id,name,base_url,model,secret_ref,provider,
                   secret_ciphertext,state,model_kind,embedding_dimensions)
               VALUES(current_setting('app.tenant_id'),:i,:o,:n,:b,:m,:r,:p,:c,'ACTIVE',:k,:d)""",
            i=cid, o=owner, n=name, b=base_url, m=model, p=provider,
            c=ciphertext, r='fernet' if ciphertext else 'none', k=model_kind, d=embedding_dimensions)
    return {'id': cid, 'name': name, 'provider': provider,
            'base_url': base_url, 'model': model, 'state': 'ACTIVE',
            'has_key': bool(ciphertext), 'model_kind': model_kind,
            'embedding_dimensions': embedding_dimensions}


def list_connections(ledger, owner):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,created_at,
                      last_tested_at,last_test_error,secret_ciphertext,model_kind,embedding_dimensions
                 FROM model_connections
                WHERE owner_id=:o AND state!='DELETED'
             ORDER BY created_at DESC""", o=owner)
        return [{'id': r[0], 'name': r[1], 'provider': r[2],
                 'base_url': r[3], 'model': r[4], 'state': r[5],
                 'created_at': r[6], 'last_tested_at': r[7],
                 'last_test_error': r[8], 'has_key': bool(r[9]), 'model_kind': r[10],
                 'embedding_dimensions': r[11]} for r in rows]


def get(ledger, owner, connection_id, with_secret=False):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,secret_ciphertext,
                      created_at,last_tested_at,last_test_error,model_kind,embedding_dimensions
                 FROM model_connections
                WHERE id=:i AND owner_id=:o AND state!='DELETED'""",
            i=connection_id, o=owner)
        if not rows:
            return None
        r = rows[0]
        result = {'id': r[0], 'name': r[1], 'provider': r[2],
                  'base_url': r[3], 'model': r[4], 'state': r[5],
                  'created_at': r[7], 'last_tested_at': r[8],
                  'last_test_error': r[9], 'has_key': bool(r[6]),
                  'model_kind': r[10], 'embedding_dimensions': r[11]}
        if with_secret:
            if r[5] not in ('ACTIVE', 'OFFLINE'):
                return None
            result['base_url'] = _validate_url(r[3])
            _validate_connection(r[10], r[2], result['base_url'], bool(r[6]))
            try:
                result['api_key'] = _decrypt(r[6]) if r[6] else ''
            except Exception as exc:
                raise ModelGatewayError("model credential unavailable") from exc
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
        if not any(fields['provider'] in providers for providers in PROVIDERS.values()):
            raise ModelGatewayError("unsupported provider")
        sets.append("provider=:p")
        params['p'] = fields['provider']
    if 'base_url' in fields:
        sets.append("base_url=:b")
        params['b'] = _validate_url(_clean(fields['base_url'], 500))
    if 'model' in fields:
        sets.append("model=:m")
        params['m'] = _clean(fields['model'], 160)
    if 'api_key' in fields:
        sets.extend(("secret_ciphertext=:c", "secret_ref=:r"))
        params['c'] = _encrypt(_clean(fields['api_key'], 4000)) if fields['api_key'] else None
        params['r'] = 'fernet' if params['c'] else 'none'
    if 'state' in fields:
        if fields['state'] not in ('ACTIVE', 'DISABLED'):
            raise ModelGatewayError("invalid state")
        sets.append("state=:s")
        params['s'] = fields['state']
    if not sets:
        raise ModelGatewayError("no changes")
    with ledger._tx() as con:
        definition = {'provider', 'base_url', 'model'} & fields.keys()
        if fields.get('state') != 'DISABLED' or definition:
            current = con.run(
                """SELECT provider,base_url,secret_ciphertext,model_kind
                   FROM model_connections
                   WHERE id=:i AND owner_id=:o AND state!='DELETED' FOR UPDATE""",
                i=connection_id, o=owner)
            if not current:
                raise ModelGatewayError("connection not found")
            provider, base_url, secret, kind = current[0]
            if kind == 'embedding' and definition:
                raise ModelGatewayError('create a new connection to change an embedding model definition')
            _validate_connection(kind, params.get('p', provider),
                           _validate_url(params.get('b', base_url)),
                           bool(params.get('c', secret)))
        rows = con.run(
            "UPDATE model_connections SET %s, updated_at=now() "
            "WHERE id=:i AND owner_id=:o AND state!='DELETED' RETURNING id"
            % ", ".join(sets), **params)
        if not rows:
            raise ModelGatewayError("connection not found")
    return get(ledger, owner, connection_id)


def delete(ledger, owner, connection_id):
    with ledger._tx() as con:
        lock_owner(con, owner)
        rows = con.run(
            """SELECT id FROM model_connections
               WHERE id=:i AND owner_id=:o AND state!='DELETED' FOR UPDATE""",
            i=connection_id, o=owner)
        if not rows:
            raise ModelGatewayError('connection not found')
        kind = con.run("SELECT model_kind FROM model_connections WHERE id=:i", i=connection_id)[0][0]
        if kind == "embedding" and con.run(
                """SELECT 1 FROM knowledge_versions v JOIN knowledge_documents d ON d.id=v.document_id
                    WHERE d.owner_id=:o AND d.state!='DELETED' AND v.state='ACTIVE'
                      AND v.embedding_connection_id=:i LIMIT 1""", i=connection_id, o=owner):
            raise ModelConnectionInUse('Embedding 连接仍被知识版本引用，请先清理其引用。')
        references = con.run(
            """SELECT
                 (SELECT count(*) FROM memory_instances
                   WHERE owner_id=:o AND model_connection_id=:i),
                 (SELECT count(*) FROM agent_deployments d JOIN agent_service_revisions r
                    ON r.deployment_id=d.id AND r.generation=d.generation
                   WHERE d.owner_id=:o AND d.state!='DELETED' AND r.model_connection_id=:i),
                 (SELECT count(*) FROM agent_sessions s JOIN agent_service_revisions r
                    ON r.id=s.service_revision_id
                   WHERE s.owner_id=:o AND s.state='ACTIVE' AND r.model_connection_id=:i)""",
            i=connection_id, o=owner)[0]
        if any(references):
            raise ModelConnectionInUse(
                '模型连接仍被 %s 个 Memory 实例、%s 个当前服务修订、%s 个未关闭会话引用。'
                '请先解绑或换绑，必要时关闭仍引用该连接的旧会话。' % tuple(references))
        con.run(
            """UPDATE model_connections SET state='DELETED', secret_ciphertext=NULL,
                      secret_ref='none', updated_at=now()
                WHERE id=:i AND owner_id=:o""", i=connection_id, o=owner)
    return {'id': connection_id, 'state': 'DELETED'}


def resolve(ledger, owner, connection_id):
    connection = get(ledger, owner, connection_id, with_secret=True)
    return connection if connection and connection["model_kind"] == "chat" else None


def embed(connection, texts):
    ollama = connection["provider"] == "ollama"
    uri = "/api/embed" if ollama else "/v1/embeddings"
    payload = {"model": connection["model"], "input": list(texts)}
    headers = {"Content-Type": "application/json"}
    if connection["api_key"]:
        headers["Authorization"] = "Bearer " + connection["api_key"]
    request = urllib.request.Request(connection["base_url"] + uri,
        data=json.dumps(payload).encode(), headers=headers)
    try:
        with model._opener(registered=True).open(
            request, timeout=config.MODEL_CONNECT_TIMEOUT_SECONDS
        ) as response:
            data = json.loads(response.read(8388608))
        if ollama:
            vectors = data["embeddings"]
        else:
            rows = data["data"]
            if any(type(row.get("index")) is not int for row in rows):
                raise ModelGatewayError("invalid embedding response indices")
            rows = sorted(rows, key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ModelGatewayError("invalid embedding response indices")
            vectors = [row["embedding"] for row in rows]
        if len(vectors) != len(texts) or any(
                not isinstance(vector, list) or len(vector) != connection["embedding_dimensions"]
                or any(type(value) not in (float, int) or not math.isfinite(value) for value in vector)
                for vector in vectors):
            raise ModelGatewayError("embedding vector dimension or value mismatch")
        return vectors
    except urllib.error.HTTPError as exc:
        raise ModelGatewayError("embedding provider HTTP %s" % exc.code) from None
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        if isinstance(exc, ModelGatewayError):
            raise
        raise ModelGatewayError("embedding provider response unavailable") from None


def _probe_embedding(connection):
    embed(connection, ["AgentOne embedding test"])


def _probe(connection):
    """One minimal provider call; returns latency or raises."""
    started = time.monotonic()
    if connection["model_kind"] == "embedding":
        _probe_embedding(connection)
        return round(time.monotonic() - started, 3)
    try:
        model.invoke([{'role': 'user', 'content': 'ping'}], max_tokens=8,
                     timeout=config.MODEL_CONNECT_TIMEOUT_SECONDS,
                     connection=connection)
    except model.ModelError as exc:
        raise ModelGatewayError(str(exc)) from None
    return round(time.monotonic() - started, 3)


def test(ledger, owner, connection_id):
    connection = get(ledger, owner, connection_id, with_secret=True)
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
