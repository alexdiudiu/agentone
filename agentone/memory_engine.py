"""Mem0 as the extraction engine, with PostgreSQL as the authoritative store.

Every adapter call is bound to an immutable scope (owner/application/end_user/
agent/session/scope).  Mem0 cannot widen or change that scope, and all reads
are re-checked against PostgreSQL before a fact is returned.

Engine updates and deletes are *proposals*: an UPDATE creates a new candidate
that supersedes the old fact when accepted; a DELETE writes a pending change
row.  Neither mutates an ACTIVE fact in place.
"""
import hashlib
import json
import logging
import uuid

from . import ai, config, memory_index
from .lease import LeaseLost, check

log = logging.getLogger("agentone.memory_engine")

EXTRACTOR = "mem0:2.1.0"
SCOPE_FIELDS = ("owner_id", "application_id", "end_user_id", "agent_id",
                "memory_instance_id", "deployment_id", "project_id",
                "session_id", "scope")


def _sha(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


def _scope_from(scope, payload):
    """Canonical scope; a bound scope always wins over model-supplied values."""
    scope = dict(scope or {})
    owner = scope.get("owner_id") or payload.get("owner_id") or payload.get("user_id")
    if not owner:
        raise ValueError("memory scope is missing owner_id")
    result = {
        "owner_id": owner,
        "application_id": scope.get("application_id", payload.get("application_id")),
        "end_user_id": scope.get("end_user_id", payload.get("end_user_id")),
        "agent_id": scope.get("agent_id") or payload.get("agent_id") or "",
        "memory_instance_id": scope.get("memory_instance_id"),
        "deployment_id": scope.get("deployment_id") or payload.get("deployment_id"),
        "project_id": scope.get("project_id") or payload.get("project_id"),
        "source_turn_id": scope.get("source_turn_id"),
        "session_id": scope.get("session_id", payload.get("session_id") or payload.get("run_id")),
        "scope": scope.get("scope") or payload.get("scope") or (
            "session" if (scope.get("session_id") or payload.get("run_id")) else "long_term"),
    }
    if result["scope"] == "session" and not result["session_id"]:
        raise ValueError("session memory requires a session_id")
    if result["scope"] == "long_term":
        result["session_id"] = None
    if not result["agent_id"]:
        raise ValueError("memory scope is missing agent_id")
    for supplied, field in (("user_id", "owner_id"), ("agent_id", "agent_id"),
                            ("run_id", "session_id")):
        value = payload.get(supplied)
        if value and scope.get(field) and str(value) != str(scope[field]):
            raise ValueError("memory scope mismatch for %s" % supplied)
    return result


def _row_matches(row, scope):
    if row.get("owner_id") != scope["owner_id"]:
        return False
    if row.get("memory_instance_id") != scope.get("memory_instance_id"):
        return False
    if not scope.get("memory_instance_id") and row.get("agent_id") != scope["agent_id"]:
        return False
    if (row.get("application_id") or None) != (scope.get("application_id") or None):
        return False
    if (row.get("end_user_id") or None) != (scope.get("end_user_id") or None):
        return False
    if (row.get("session_id") or None) != (scope.get("session_id") or None):
        return False
    if (row.get("deployment_id") or None) != (scope.get("deployment_id") or None):
        return False
    if (row.get("project_id") or None) != (scope.get("project_id") or None):
        return False
    return row.get("scope") == scope["scope"]


class BridgeEmbedder:
    """Mem0 embedder interface backed by the shared Ollama service."""

    class _Cfg:
        embedding_dims = config.MEMORY_EMBED_DIM

    config = _Cfg()

    @staticmethod
    def _text(value):
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, dict):
                    parts.append(str(item.get("content") or ""))
                else:
                    parts.append(str(item))
            return "\n".join(parts)
        return str(value or "")

    def embed(self, text, memory_action=None):
        return ai.embed([self._text(text)])[0]

    def embed_batch(self, texts, memory_action="add"):
        return ai.embed([self._text(t) for t in texts])


class PgHistory:
    """Mem0 history manager writing to memory_events (no SQLite)."""

    def __init__(self, ledger, guard=None):
        self.ledger = ledger
        self.guard = guard

    def _owner(self, con, memory_id):
        rows = con.run("SELECT owner_id FROM memory_facts WHERE id=:i",
                       i=memory_id)
        return rows[0][0] if rows else "engine"

    def save_messages(self, messages, session_scope):
        return None

    def get_last_messages(self, session_scope, limit=10):
        return []

    def add_history(self, memory_id, old_memory, new_memory, event,
                    created_at=None, updated_at=None, is_deleted=0,
                    actor_id=None, role=None):
        check(self.guard)
        with self.ledger._tx() as con:
            check(self.guard, con)
            owner = self._owner(con, memory_id)
            con.run("""INSERT INTO memory_events(owner_id,fact_id,action,actor,detail)
                       VALUES(:o,:f,:a,:u,(:d)::jsonb)""",
                    o=owner, f=memory_id, a="engine." + str(event).lower(),
                    u=actor_id,
                    d=json.dumps({"old": old_memory, "new": new_memory,
                                  "is_deleted": int(is_deleted or 0),
                                  "role": role}))

    def batch_add_history(self, records):
        for record in records or []:
            self.add_history(
                record.get("memory_id"), record.get("old_memory"),
                record.get("new_memory"), record.get("event", "ADD"),
                created_at=record.get("created_at"),
                updated_at=record.get("updated_at"),
                is_deleted=record.get("is_deleted", 0),
                actor_id=record.get("actor_id"), role=record.get("role"))

    def get_history(self, memory_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT action,actor,detail,created_at FROM memory_events
                    WHERE fact_id=:f ORDER BY created_at, id""", f=memory_id)
            return [{"id": i, "memory_id": memory_id,
                     "event": r[0], "actor_id": r[1], "detail": r[2],
                     "created_at": r[3]} for i, r in enumerate(rows)]

    def close(self):
        return None

    def reset(self):
        return None


class NullEntityStore:
    """Entity links are not part of the product model; discard them."""

    def create_col(self, name=None, vector_size=None, distance=None):
        return None

    def list(self, filters=None, top_k=None):
        return [], None

    def search(self, query=None, vectors=None, top_k=5, filters=None):
        return []

    def search_batch(self, queries=None, vectors_list=None, top_k=1,
                     filters=None):
        return [[] for _ in (queries or [])]

    def insert(self, vectors, payloads=None, ids=None):
        return None

    def update(self, vector_id, vector=None, payload=None):
        return None

    def delete(self, vector_id):
        return None

    def get(self, vector_id):
        return None

    def list_cols(self):
        return []

    def delete_col(self):
        return None

    def col_info(self):
        return {}

    def reset(self):
        return None

    def keyword_search(self, query, top_k=5, filters=None):
        return None


class _Hit:
    def __init__(self, id, payload, score=0.0):
        self.id = id
        self.payload = payload
        self.score = score


class PgFactStore:
    """Mem0 vector-store interface backed by memory_facts + Qdrant."""

    def __init__(self, ledger, scope=None, collection=None, guard=None):
        self.ledger = ledger
        self.scope = dict(scope) if scope else None
        self.collection = collection or config.MEMORY_COLLECTION
        self.guard = guard

    def _scope(self, payload=None):
        if self.scope:
            return _scope_from(self.scope, payload or {})
        return _scope_from({}, payload or {})

    def _row_payload(self, row):
        return {
            "data": row.get("text") or "",
            "hash": row.get("sha256"),
            "user_id": row.get("owner_id"),
            "owner_id": row.get("owner_id"),
            "run_id": row.get("session_id"),
            "session_id": row.get("session_id"),
            "agent_id": row.get("agent_id"),
            "memory_instance_id": row.get("memory_instance_id"),
            "deployment_id": row.get("deployment_id"),
            "project_id": row.get("project_id"),
            "application_id": row.get("application_id"),
            "end_user_id": row.get("end_user_id"),
            "scope": row.get("scope"),
            "state": row.get("state"),
            "revision": row.get("revision", 1),
        }

    def _load_row(self, con, fact_id):
        rows = con.run(
            """SELECT id,owner_id,application_id,end_user_id,agent_id,session_id,
                      scope,text,state,content_sha256,revision,supersedes,memory_instance_id,
                      deployment_id,project_id
                 FROM memory_facts WHERE id=:i""", i=fact_id)
        if not rows:
            return None
        r = rows[0]
        return {"id": r[0], "owner_id": r[1], "application_id": r[2],
                "end_user_id": r[3], "agent_id": r[4], "session_id": r[5],
                "scope": r[6], "text": r[7], "state": r[8], "sha256": r[9],
                "revision": r[10], "supersedes": r[11],
                "memory_instance_id": r[12], "deployment_id": r[13],
                "project_id": r[14]}

    def _insert_row(self, pid, payload, scope):
        text = str(payload.get("data") or "")
        sha = str(payload.get("hash") or _sha(text))
        with self.ledger._tx() as con:
            check(self.guard, con)
            memory_index.lock_memory_write(con)
            con.run(
                """INSERT INTO memory_facts(
                       id,owner_id,application_id,end_user_id,agent_id,session_id,
                       scope,text,state,source_turn_id,extractor,engine_id,
                       content_sha256,index_state,revision,memory_instance_id,
                       deployment_id,project_id,expires_at)
                   VALUES(:i,:o,:a,:u,:g,:s,:sc,:t,'CANDIDATE',:src,:x,:e,:h,'INDEXED',1,:m,
                          :d,:pj,
                          CASE WHEN :sc='session' THEN now()+interval '7 days' ELSE NULL END)
                   ON CONFLICT (id) DO NOTHING""",
                i=pid, o=scope["owner_id"], a=scope["application_id"],
                u=scope["end_user_id"], g=scope["agent_id"],
                s=scope["session_id"], sc=scope["scope"], t=text,
                src=scope.get("source_turn_id"), m=scope.get("memory_instance_id"),
                d=scope.get("deployment_id"), pj=scope.get("project_id"),
                x=payload.get("extractor") or EXTRACTOR, e=pid, h=sha)
        return sha

    # ---------------------------------------------------------- contract
    def _ns(self):
        return memory_index.active_collection(self.ledger)

    def create_col(self, name=None, vector_size=None, distance=None):
        ai.ensure_collection(name or self._ns())

    def insert(self, vectors, payloads=None, ids=None):
        payloads = payloads or [{} for _ in vectors]
        ids = ids or [None] * len(vectors)
        for vector, payload, pid in zip(vectors, payloads, ids):
            if not pid:
                raise ValueError("memory insert requires an id")
            check(self.guard)
            scope = self._scope(payload)
            sha = self._insert_row(pid, payload, scope)
            check(self.guard)
            if vector is None:
                vector = ai.embed([str(payload.get("data") or "")])[0]
            point = self._row_payload({
                "id": pid, "text": payload.get("data") or "",
                "sha256": sha, "owner_id": scope["owner_id"],
                "application_id": scope["application_id"],
                "end_user_id": scope["end_user_id"],
                "agent_id": scope["agent_id"],
                "memory_instance_id": scope.get("memory_instance_id"),
                "deployment_id": scope.get("deployment_id"),
                "project_id": scope.get("project_id"),
                "session_id": scope["session_id"], "scope": scope["scope"],
                "state": "CANDIDATE", "revision": 1})
            # Locator-only payload: the fact text stays in PostgreSQL.
            point.pop("data", None)
            point.update(kind="fact", record_id=pid)
            check(self.guard)
            ai.upsert([{"id": memory_index.point_id("fact", pid, 1),
                        "vector": vector, "payload": point}],
                      name=self._ns())

    def search(self, query=None, vectors=None, top_k=5, filters=None):
        scope = self._scope()
        must = [
            {"key": "kind", "match": {"value": "fact"}},
            {"key": "owner_id", "match": {"value": scope["owner_id"]}},
            {"key": "memory_instance_id" if scope.get("memory_instance_id") else "agent_id",
             "match": {"value": scope.get("memory_instance_id") or scope["agent_id"]}},
            *([{"key": field, "match": {"value": scope[field]}} for field in
               ("deployment_id", "project_id") if scope.get(field)]),
            {"key": "scope", "match": {"value": scope["scope"]}},
            {"key": "state", "match": {"any": ["ACTIVE", "CANDIDATE"]}},
        ]
        if scope["session_id"]:
            must.append({"key": "session_id",
                         "match": {"value": scope["session_id"]}})
        result = ai.search(vectors, query_filter={"must": must},
                           limit=max(int(top_k) * 2, 10), name=self._ns())
        hits, seen = [], set()
        with self.ledger._tx() as con:
            for point in result.get("result") or []:
                record_id = memory_index.hit_record_id(point)
                if not record_id or record_id in seen:
                    continue
                row = self._load_row(con, record_id)
                if not row or not _row_matches(row, scope):
                    continue
                if row["state"] not in ("ACTIVE", "CANDIDATE"):
                    continue
                if not memory_index.hit_matches_revision(point, row["revision"]):
                    continue
                seen.add(record_id)
                hits.append(_Hit(row["id"], self._row_payload(row),
                                 point.get("score", 0.0)))
                if len(hits) >= int(top_k):
                    break
        return hits

    def get(self, vector_id):
        scope = None
        with self.ledger._tx() as con:
            row = self._load_row(con, vector_id)
        if not row:
            return None
        if self.scope:
            scope = self._scope()
            if not _row_matches(row, scope):
                return None
        return _Hit(row["id"], self._row_payload(row))

    def update(self, vector_id, vector=None, payload=None):
        """Create a superseding candidate; never overwrite the ACTIVE fact."""
        current = self.get(vector_id)
        if current is None:
            raise ValueError("memory not found")
        old = self._load_row_from_payload(current)
        text = str((payload or {}).get("data") or current.payload.get("data") or "")
        if not text.strip():
            raise ValueError("memory update requires text")
        check(self.guard)
        scope = self._scope()
        new_id = str(uuid.uuid4())
        sha = _sha(text)
        with self.ledger._tx() as con:
            check(self.guard, con)
            memory_index.lock_memory_write(con)
            con.run(
                """INSERT INTO memory_facts(
                       id,owner_id,application_id,end_user_id,agent_id,session_id,
                       scope,text,state,source_turn_id,extractor,engine_id,
                       content_sha256,index_state,revision,supersedes,memory_instance_id,
                       deployment_id,project_id,expires_at)
                   VALUES(:i,:o,:a,:u,:g,:s,:sc,:t,'CANDIDATE',:src,:x,:e,:h,'INDEXED',1,:sup,:m,
                          :d,:pj,
                          CASE WHEN :sc='session' THEN now()+interval '7 days' ELSE NULL END)""",
                i=new_id, o=old["owner_id"], a=old["application_id"],
                u=old["end_user_id"], g=old["agent_id"], s=old["session_id"],
                sc=old["scope"], t=text, x=EXTRACTOR, e=new_id, h=sha,
                sup=old["id"], src=scope.get("source_turn_id"),
                m=scope.get("memory_instance_id"),
                d=old.get("deployment_id"), pj=old.get("project_id"))
        vector = vector or ai.embed([text])[0]
        point = self._row_payload({
            "text": text, "sha256": sha, "owner_id": old["owner_id"],
            "application_id": old["application_id"],
            "end_user_id": old["end_user_id"], "agent_id": old["agent_id"],
            "memory_instance_id": old.get("memory_instance_id"),
            "deployment_id": old.get("deployment_id"),
            "project_id": old.get("project_id"),
            "session_id": old["session_id"], "scope": old["scope"],
            "state": "CANDIDATE", "revision": 1})
        point.pop("data", None)
        point.update(kind="fact", record_id=new_id, supersedes=old["id"])
        check(self.guard)
        ai.upsert([{"id": memory_index.point_id("fact", new_id, 1),
                    "vector": vector, "payload": point}],
                  name=self._ns())

    @staticmethod
    def _load_row_from_payload(hit):
        payload = hit.payload or {}
        return {"id": hit.id, "owner_id": payload.get("owner_id"),
                "application_id": payload.get("application_id"),
                "end_user_id": payload.get("end_user_id"),
                "agent_id": payload.get("agent_id"),
                "memory_instance_id": payload.get("memory_instance_id"),
                "deployment_id": payload.get("deployment_id"),
                "project_id": payload.get("project_id"),
                "session_id": payload.get("session_id"),
                "scope": payload.get("scope"), "text": payload.get("data"),
                "sha256": payload.get("hash"), "state": payload.get("state"),
                "revision": payload.get("revision", 1),
                "supersedes": payload.get("supersedes")}

    def delete(self, vector_id):
        """Record a deletion proposal; an ACTIVE fact stays visible until review."""
        current = self.get(vector_id)
        if current is None:
            raise ValueError("memory not found")
        check(self.guard)
        owner = current.payload.get("owner_id")
        with self.ledger._tx() as con:
            check(self.guard, con)
            con.run(
                """INSERT INTO memory_fact_changes(id,owner_id,fact_id,action,state)
                   VALUES(:i,:o,:f,'delete','PENDING')""",
                i=str(uuid.uuid4()), o=owner, f=vector_id)

    def list(self, filters=None, top_k=None):
        scope = self._scope()
        clauses = ["owner_id=:o", "scope=:sc",
                   "state IN ('ACTIVE','CANDIDATE')"]
        params = {"o": scope["owner_id"],
                  "sc": scope["scope"], "n": int(top_k or 100)}
        if not scope.get("memory_instance_id"):
            clauses.append("agent_id=:g")
            params["g"] = scope["agent_id"]
        for field in ("application_id", "end_user_id", "session_id", "memory_instance_id",
                      "deployment_id", "project_id"):
            value = scope.get(field)
            if value is None:
                clauses.append("%s IS NULL" % field)
            else:
                clauses.append("%s=:%s" % (field, field))
                params[field] = value
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,application_id,end_user_id,agent_id,
                          session_id,scope,text,state,content_sha256,revision,memory_instance_id
                     FROM memory_facts WHERE """ + " AND ".join(clauses) +
                " ORDER BY updated_at DESC LIMIT :n", **params)
            return [_Hit(r[0], self._row_payload({
                "owner_id": r[1], "application_id": r[2], "end_user_id": r[3],
                "agent_id": r[4], "session_id": r[5], "scope": r[6],
                "text": r[7], "state": r[8], "sha256": r[9],
                "revision": r[10], "memory_instance_id": r[11]})) for r in rows], None

    def list_cols(self):
        return [self._ns()]

    def delete_col(self):
        return None

    def col_info(self):
        return {}

    def reset(self):
        return None

    def keyword_search(self, query, top_k=5, filters=None):
        return None


def build_engine(ledger, scope=None, guard=None, llm=None):
    """Construct a Mem0 Memory with our storage, embedder and history."""
    from mem0 import Memory
    from mem0.configs.base import MemoryConfig
    from mem0.utils.factory import LlmFactory

    provider = (getattr(config, 'MODEL_PROVIDER', 'anthropic') or 'anthropic').lower()
    llm_config = {
        "model": config.MODEL_NAME,
        "api_key": config.MODEL_KEY,
        "max_tokens": 1500,
        "temperature": 0.1,
    }
    if provider == 'openai':
        llm_config["openai_base_url"] = config.MODEL_BASE_URL
    else:
        llm_config["anthropic_base_url"] = config.MODEL_BASE_URL
    cfg = MemoryConfig(version="v1.1")
    mem = object.__new__(Memory)
    mem.config = cfg
    mem.embedding_model = BridgeEmbedder()
    mem.vector_store = PgFactStore(ledger, scope=scope, guard=guard)
    mem.llm = llm if llm is not None else LlmFactory.create(provider, llm_config)
    mem.db = PgHistory(ledger, guard=guard)
    mem.collection_name = config.MEMORY_COLLECTION
    mem.api_version = "v1.1"
    mem.custom_instructions = None
    mem.reranker = None
    mem._entity_store = NullEntityStore()
    return mem


def extract(ledger, messages, owner, agent_id, session_id=None,
            application_id=None, end_user_id=None, scope="long_term",
            guard=None, memory_instance_id=None, source_turn_id=None, llm=None,
            deployment_id=None, project_id=None):
    """Run Mem0 extraction; new facts land as CANDIDATE in PostgreSQL."""
    scope_ctx = {"owner_id": owner, "agent_id": agent_id,
                 "session_id": session_id, "application_id": application_id,
                 "end_user_id": end_user_id, "scope": scope,
                 "memory_instance_id": memory_instance_id,
                 "deployment_id": deployment_id, "project_id": project_id,
                 "source_turn_id": source_turn_id}
    engine = build_engine(ledger, scope=scope_ctx, guard=guard, llm=llm)
    metadata = {"application_id": application_id,
                "end_user_id": end_user_id,
                "deployment_id": deployment_id,
                "project_id": project_id,
                "scope": scope}
    return engine.add(
        messages, user_id=owner, agent_id=agent_id,
        run_id=session_id if scope == "session" else None,
        metadata=metadata, infer=True)
