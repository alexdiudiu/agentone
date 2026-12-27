"""Tenant model connections and envelope encryption.

The API never returns a provider key.  Connections are owner-scoped; the
runtime resolves a connection by id and the gateway decrypts it in-process.
"""
import base64
import hashlib
import ipaddress
import json
import math
import socket
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid

from . import config, model
from .lifecycle import lock_owner

PROVIDERS = {"chat": ("anthropic", "openai"), "embedding": ("ollama", "openai")}
OLLAMA_ORIGIN = "http://agentone-embedder.agentone-ai.svc.cluster.local:11434"
BUILTIN_ORIGINS = (
    {"id": "origin-builtin-vllm", "origin": config.MODEL_LOCAL_ORIGIN,
     "name": "平台内置 vLLM（OpenAI 兼容）", "state": "ACTIVE", "builtin": True},
    {"id": "origin-builtin-embedder", "origin": OLLAMA_ORIGIN,
     "name": "平台内置 Embedder（Ollama）", "state": "ACTIVE", "builtin": True},
)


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


def _canonical_origin(parsed):
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return ""
    default_port = 443 if parsed.scheme == "https" else 80 if parsed.scheme == "http" else None
    port = parsed.port
    host_part = "[%s]" % host if ":" in host else host
    if port is not None and port != default_port:
        host_part += ":%d" % port
    return "%s://%s" % (parsed.scheme, host_part)


def normalize_origin(value):
    raw = str(value or "").strip()
    if not raw or len(raw) > 500:
        raise ModelGatewayError("模型来源地址必填且不超过 500 字符")
    try:
        parsed = urllib.parse.urlsplit(raw)
        origin = _canonical_origin(parsed)
    except ValueError as exc:
        raise ModelGatewayError("模型来源地址格式无效") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ModelGatewayError("模型来源地址必须为完整 http(s) 地址")
    if parsed.username is not None or parsed.password is not None:
        raise ModelGatewayError("模型来源地址不能包含账号或密码")
    if parsed.query or parsed.fragment or parsed.path.rstrip("/") not in ("", "/v1"):
        raise ModelGatewayError("模型来源地址只能填写 Origin 或 /v1 前缀")
    if parsed.scheme != "https":
        raise ModelGatewayError("外部模型来源必须使用 HTTPS")
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local") or host.endswith(".internal"):
        raise ModelGatewayError("不允许将本地或内网地址加入模型来源")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ModelGatewayError("不允许将内网、回环或元数据地址加入模型来源")
    return origin


def _origin_tx(ledger):
    try:
        return ledger._tx(privileged=True)
    except TypeError:
        return ledger._tx()


def _db_origins(ledger, include_disabled=False):
    if ledger is None:
        return []
    try:
        with _origin_tx(ledger) as con:
            rows = con.run("SELECT origin,state FROM model_origins")
    except Exception:
        return []
    return [r[0] for r in rows if r and (include_disabled or r[1] == "ACTIVE")]


def ensure_origins(ledger):
    """Seed protected builtin origins and import HTTPS env origins once."""
    try:
        with _origin_tx(ledger) as con:
            for item in BUILTIN_ORIGINS:
                con.run(
                    """INSERT INTO model_origins(id,origin,name,state,builtin,created_by)
                       VALUES(:i,:o,:n,'ACTIVE',true,'system')
                       ON CONFLICT(origin) DO NOTHING""",
                    i=item["id"], o=item["origin"], n=item["name"])
            for raw in config.MODEL_ALLOWED_ORIGINS:
                try:
                    origin = normalize_origin(raw)
                except ModelGatewayError:
                    continue
                if origin in {x["origin"] for x in BUILTIN_ORIGINS}:
                    continue
                oid = "origin-env-" + hashlib.sha256(origin.encode()).hexdigest()[:16]
                con.run(
                    """INSERT INTO model_origins(id,origin,name,state,builtin,created_by)
                       VALUES(:i,:o,'环境配置来源','ACTIVE',false,'env-bootstrap')
                       ON CONFLICT(origin) DO NOTHING""", i=oid, o=origin)
    except Exception:
        pass


def _validate_url(base_url, ledger=None):
    try:
        parsed = urllib.parse.urlsplit(base_url)
        origin = _canonical_origin(parsed)
    except ValueError:
        raise ModelGatewayError("模型来源未获平台批准；请检查模型地址")
    allowed_builtin = {config.MODEL_LOCAL_ORIGIN, OLLAMA_ORIGIN}
    allowed_external = set(config.MODEL_ALLOWED_ORIGINS) | set(_db_origins(ledger))
    allowed = origin in allowed_builtin or (
        parsed.scheme == "https" and origin in allowed_external)
    if (not allowed or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.path.rstrip("/") not in ("", "/v1")):
        raise ModelGatewayError(
            "模型来源未获平台批准（%s）；请选择已批准的模型来源或联系平台管理员添加"
            % (origin or base_url))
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


def _token_setting(value, name, *, minimum, maximum):
    if value is None or value == "":
        return None
    if type(value) is not int and not (isinstance(value, str) and value.strip().isdigit()):
        raise ModelGatewayError("%s must be an integer" % name)
    value = int(value)
    if not minimum <= value <= maximum:
        raise ModelGatewayError("%s must be %d-%d" % (name, minimum, maximum))
    return value


def _validate_context_fields(kind, context_window, max_output_tokens):
    if kind != "chat":
        if context_window is not None or max_output_tokens is not None:
            raise ModelGatewayError("context_window/max_output_tokens only apply to chat models")
        return None, None
    context_window = _token_setting(context_window, "context_window", minimum=512, maximum=10_000_000)
    max_output_tokens = _token_setting(max_output_tokens, "max_output_tokens", minimum=1, maximum=1_000_000)
    if context_window is not None and max_output_tokens is not None \
            and max_output_tokens > context_window:
        raise ModelGatewayError("max_output_tokens must not exceed context_window")
    return context_window, max_output_tokens


def _origin_row(r):
    return {"id": r[0], "origin": r[1], "name": r[2], "state": r[3],
            "builtin": bool(r[4]), "created_by": r[5], "created_at": r[6],
            "updated_at": r[7]}


def list_origins(ledger, include_disabled=False, with_usage=False):
    ensure_origins(ledger)
    try:
        with _origin_tx(ledger) as con:
            rows = con.run(
                """SELECT id,origin,name,state,builtin,created_by,created_at,updated_at
                     FROM model_origins ORDER BY builtin DESC, name, origin""")
            usage_rows = []
            if with_usage:
                usage_rows = con.run(
                    """SELECT lower(base_url),count(*) FROM model_connections
                        WHERE state!='DELETED' GROUP BY lower(base_url)""")
    except Exception:
        return [dict(x) for x in BUILTIN_ORIGINS]
    usage = {r[0]: int(r[1]) for r in usage_rows}
    out = []
    for r in rows:
        item = _origin_row(r)
        if not include_disabled and item["state"] != "ACTIVE":
            continue
        if with_usage:
            item["connections"] = usage.get(item["origin"].lower(), 0)
        out.append(item)
    return out


def get_origin(ledger, origin_id):
    with _origin_tx(ledger) as con:
        rows = con.run(
            """SELECT id,origin,name,state,builtin,created_by,created_at,updated_at
                 FROM model_origins WHERE id=:i""", i=origin_id)
    return _origin_row(rows[0]) if rows else None


def create_origin(ledger, origin, name, created_by=None):
    origin = normalize_origin(origin)
    name = _clean(name, 120)
    oid = "origin-" + uuid.uuid4().hex[:16]
    with _origin_tx(ledger) as con:
        existing = con.run("SELECT id FROM model_origins WHERE origin=:o", o=origin)
        if existing:
            raise ModelGatewayError("该模型来源已存在")
        con.run(
            """INSERT INTO model_origins(id,origin,name,state,builtin,created_by)
               VALUES(:i,:o,:n,'ACTIVE',false,:c)""",
            i=oid, o=origin, n=name, c=created_by)
    return get_origin(ledger, oid)


def update_origin_state(ledger, origin_id, state):
    if state not in ("ACTIVE", "DISABLED"):
        raise ModelGatewayError("来源状态必须为 ACTIVE 或 DISABLED")
    with _origin_tx(ledger) as con:
        rows = con.run(
            """SELECT id,origin,state,builtin FROM model_origins
                 WHERE id=:i FOR UPDATE""", i=origin_id)
        if not rows:
            raise ModelGatewayError("模型来源不存在")
        oid, origin, current, builtin = rows[0]
        if builtin and state != "ACTIVE":
            raise ModelGatewayError("内置模型来源不可停用")
        if state == "DISABLED":
            refs = con.run(
                """SELECT count(*) FROM model_connections
                    WHERE state!='DELETED' AND lower(base_url)=lower(:o)""",
                o=origin)[0][0]
            if int(refs or 0) > 0:
                raise ModelGatewayError("该模型来源仍被 %d 个模型连接引用，无法停用" % int(refs))
        con.run(
            """UPDATE model_origins SET state=:s,updated_at=now()
                 WHERE id=:i""", s=state, i=origin_id)
    return get_origin(ledger, origin_id)


def delete_origin(ledger, origin_id):
    with _origin_tx(ledger) as con:
        rows = con.run(
            """SELECT id,origin,builtin FROM model_origins
                 WHERE id=:i FOR UPDATE""", i=origin_id)
        if not rows:
            raise ModelGatewayError("模型来源不存在")
        oid, origin, builtin = rows[0]
        if builtin:
            raise ModelGatewayError("内置模型来源不可删除")
        refs = con.run(
            """SELECT count(*) FROM model_connections
                WHERE state!='DELETED' AND lower(base_url)=lower(:o)""",
            o=origin)[0][0]
        if int(refs or 0) > 0:
            raise ModelGatewayError("该模型来源仍被 %d 个模型连接引用，无法删除" % int(refs))
        con.run("DELETE FROM model_origins WHERE id=:i", i=origin_id)
    return {"id": origin_id, "deleted": True}


def create(ledger, owner, name, provider, base_url, model, api_key, *,
           model_kind="chat", embedding_dimensions=None,
           context_window=None, max_output_tokens=None):
    provider = str(provider or "anthropic")
    if model_kind == "embedding":
        if type(embedding_dimensions) is not int or not 1 <= embedding_dimensions <= 8192:
            raise ModelGatewayError("embedding_dimensions must be an integer from 1 to 8192")
    elif embedding_dimensions is not None:
        raise ModelGatewayError("embedding_dimensions only applies to embedding models")
    context_window, max_output_tokens = _validate_context_fields(
        model_kind, context_window, max_output_tokens)
    name = _clean(name, 120)
    model = _clean(model, 160)
    base_url = _validate_url(_clean(base_url, 500), ledger)
    _validate_connection(model_kind, provider, base_url, bool(api_key))
    ciphertext = _encrypt(_clean(api_key, 4000)) if api_key else None
    cid = str(uuid.uuid4())
    with ledger._tx() as con:
        con.run(
            """INSERT INTO model_connections(
                   tenant_id,id,owner_id,name,base_url,model,secret_ref,provider,
                   secret_ciphertext,state,model_kind,embedding_dimensions,
                   context_window,max_output_tokens)
               VALUES(current_setting('app.tenant_id'),:i,:o,:n,:b,:m,:r,:p,:c,'ACTIVE',:k,:d,:cw,:mo)""",
            i=cid, o=owner, n=name, b=base_url, m=model, p=provider,
            c=ciphertext, r='fernet' if ciphertext else 'none', k=model_kind,
            d=embedding_dimensions, cw=context_window, mo=max_output_tokens)
    return {'id': cid, 'name': name, 'provider': provider,
            'base_url': base_url, 'model': model, 'state': 'ACTIVE',
            'has_key': bool(ciphertext), 'model_kind': model_kind,
            'embedding_dimensions': embedding_dimensions,
            'context_window': context_window, 'max_output_tokens': max_output_tokens}


def list_connections(ledger, owner):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,created_at,
                      last_tested_at,last_test_error,secret_ciphertext,model_kind,embedding_dimensions,
                      context_window,max_output_tokens
                 FROM model_connections
                WHERE owner_id=:o AND state!='DELETED'
             ORDER BY created_at DESC""", o=owner)
        return [{'id': r[0], 'name': r[1], 'provider': r[2],
                 'base_url': r[3], 'model': r[4], 'state': r[5],
                 'created_at': r[6], 'last_tested_at': r[7],
                 'last_test_error': r[8], 'has_key': bool(r[9]), 'model_kind': r[10],
                 'embedding_dimensions': r[11], 'context_window': r[12],
                 'max_output_tokens': r[13]} for r in rows]


def get(ledger, owner, connection_id, with_secret=False):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,name,provider,base_url,model,state,secret_ciphertext,
                      created_at,last_tested_at,last_test_error,model_kind,embedding_dimensions,
                      context_window,max_output_tokens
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
                  'model_kind': r[10], 'embedding_dimensions': r[11],
                  'context_window': r[12], 'max_output_tokens': r[13]}
        if with_secret:
            if r[5] not in ('ACTIVE', 'OFFLINE'):
                return None
            result['base_url'] = _validate_url(r[3], ledger)
            _validate_connection(r[10], r[2], result['base_url'], bool(r[6]))
            try:
                result['api_key'] = _decrypt(r[6]) if r[6] else ''
            except Exception as exc:
                raise ModelGatewayError("model credential unavailable") from exc
        return result


def update(ledger, owner, connection_id, **fields):
    allowed = {'name', 'provider', 'base_url', 'model', 'api_key', 'state',
               'context_window', 'max_output_tokens'}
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
        params['b'] = _validate_url(_clean(fields['base_url'], 500), ledger)
    if 'model' in fields:
        sets.append("model=:m")
        params['m'] = _clean(fields['model'], 160)
    if 'api_key' in fields:
        sets.extend(("secret_ciphertext=:c", "secret_ref=:r"))
        params['c'] = _encrypt(_clean(fields['api_key'], 4000)) if fields['api_key'] else None
        params['r'] = 'fernet' if params['c'] else 'none'
    if 'context_window' in fields:
        sets.append("context_window=:cw")
        params['cw'] = fields['context_window']
    if 'max_output_tokens' in fields:
        sets.append("max_output_tokens=:mo")
        params['mo'] = fields['max_output_tokens']
    if 'state' in fields:
        if fields['state'] not in ('ACTIVE', 'DISABLED'):
            raise ModelGatewayError("invalid state")
        sets.append("state=:s")
        params['s'] = fields['state']
    if not sets:
        raise ModelGatewayError("no changes")
    with ledger._tx() as con:
        definition = {'provider', 'base_url', 'model'} & fields.keys()
        context_change = ('context_window' in fields or 'max_output_tokens' in fields)
        if fields.get('state') != 'DISABLED' or definition or context_change:
            current = con.run(
                """SELECT provider,base_url,secret_ciphertext,model_kind,
                          context_window,max_output_tokens
                   FROM model_connections
                   WHERE id=:i AND owner_id=:o AND state!='DELETED' FOR UPDATE""",
                i=connection_id, o=owner)
            if not current:
                raise ModelGatewayError("connection not found")
            provider, base_url, secret, kind, cur_ctx, cur_out = current[0]
            if kind == 'embedding' and definition:
                raise ModelGatewayError('create a new connection to change an embedding model definition')
            if context_change:
                new_ctx = params.get('cw', cur_ctx)
                new_out = params.get('mo', cur_out)
                _validate_context_fields(kind, new_ctx, new_out)
            _validate_connection(kind, params.get('p', provider),
                           _validate_url(params.get('b', base_url), ledger),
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


def embed(connection, texts, timeout=None):
    ollama = connection["provider"] == "ollama"
    uri = "/api/embed" if ollama else "/v1/embeddings"
    payload = {"model": connection["model"], "input": list(texts)}
    headers = {"Content-Type": "application/json"}
    if connection["api_key"]:
        headers["Authorization"] = "Bearer " + connection["api_key"]
    request = urllib.request.Request(connection["base_url"] + uri,
        data=json.dumps(payload).encode(), headers=headers)
    timeout = int(timeout or config.MODEL_EMBED_TIMEOUT_SECONDS)
    try:
        with model._opener(registered=True).open(
            request, timeout=timeout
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
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise ModelGatewayError(
                "embedding provider timeout after %ss" % timeout) from None
        raise ModelGatewayError("embedding provider connection unavailable") from None
    except (TimeoutError, socket.timeout):
        raise ModelGatewayError("embedding provider timeout after %ss" % timeout) from None
    except json.JSONDecodeError:
        raise ModelGatewayError("embedding provider returned invalid JSON") from None
    except ModelGatewayError:
        raise
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise ModelGatewayError(
            "embedding provider response unavailable: %s" % type(exc).__name__) from None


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
