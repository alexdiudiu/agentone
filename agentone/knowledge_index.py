"""Knowledge ingestion and vector retrieval.

PostgreSQL keeps the source text and chunk table; Qdrant holds derived vectors
with locator-only payloads.  Lexical search in CapabilityStore remains the
fallback whenever ingestion is not READY or the vector services fail.
"""
from contextlib import nullcontext
import hashlib
import logging
import uuid

from . import ai, config, model_gateway
from .lease import LeaseLost, check

log = logging.getLogger("agentone.knowledge_index")

MAX_CHUNKS = 500
CHUNK_CHARS = 800
CHUNK_OVERLAP = 100


def _sha(text):
    return hashlib.sha256((text or "").encode()).hexdigest()


def chunk_text(content, size=CHUNK_CHARS, overlap=CHUNK_OVERLAP,
               limit=MAX_CHUNKS):
    """Paragraph-aware chunks with a bounded tail overlap."""
    text = (content or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    pieces = []
    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > size:
            pieces.append(paragraph[:size])
            paragraph = paragraph[size - overlap:]
        pieces.append(paragraph)
    chunks = []
    current = ""
    for piece in pieces:
        if not current:
            current = piece
        elif len(current) + 2 + len(piece) <= size:
            current += "\n\n" + piece
        else:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            if tail and len(tail) + 2 + len(piece) > size:
                tail = tail[:max(0, size - len(piece) - 2)]
            current = (tail + "\n\n" + piece) if tail else piece
    if current:
        chunks.append(current)
    return chunks[:limit]


def _collection(connection_id):
    return ("agentone_knowledge_" + uuid.UUID(connection_id).hex
            if connection_id else config.KNOWLEDGE_COLLECTION)


def _embedding_space(ledger, owner, connection_id, timeout=None):
    if connection_id is None:
        return ai.embed, "bge-m3", config.MEMORY_EMBED_DIM
    connection = model_gateway.get(ledger, owner, connection_id, with_secret=True)
    if not connection or connection["model_kind"] != "embedding":
        raise model_gateway.ModelGatewayError("knowledge embedding connection unavailable")
    return (lambda texts: model_gateway.embed(connection, texts, timeout=timeout),
            connection["model"], connection["embedding_dimensions"])


def _status(ledger, version_id, state, stage=None, error=None, connection=None, **extra):
    with (nullcontext(connection) if connection is not None else ledger._tx()) as con:
        con.run(
            """INSERT INTO knowledge_ingestions(
                   tenant_id,id,version_id,owner_id,state,stage,attempts,error,
                   chunk_count,embedding_model,embedding_dim,collection,
                   truncated,omitted_chunks)
               VALUES(current_setting('app.tenant_id'),:i,:v,'',:s,:st,0,:e,:n,:m,:d,:c,:tr,:om)
               ON CONFLICT (version_id) DO UPDATE SET
                   state=EXCLUDED.state, stage=EXCLUDED.stage,
                   error=EXCLUDED.error,
                   chunk_count=COALESCE(EXCLUDED.chunk_count,
                                        knowledge_ingestions.chunk_count),
                   embedding_model=EXCLUDED.embedding_model,
                   embedding_dim=EXCLUDED.embedding_dim, collection=EXCLUDED.collection,
                   truncated=EXCLUDED.truncated,
                   omitted_chunks=EXCLUDED.omitted_chunks,
                   updated_at=now()""",
            i="ing_" + version_id, v=version_id, s=state, st=stage,
            e=None if error is None else str(error)[:1000],
            n=extra.get("chunk_count"), m=extra.get("embedding_model", "bge-m3"),
            d=extra.get("embedding_dim", config.MEMORY_EMBED_DIM),
            c=extra.get("collection", config.KNOWLEDGE_COLLECTION),
            tr=bool(extra.get("truncated")),
            om=extra.get("omitted_chunks"))


def _progress(ledger, version_id, stage, done, total):
    try:
        with ledger._tx() as con:
            con.run(
                """UPDATE knowledge_ingestions SET stage=:st,
                          progress_chunks=:d,total_chunks=:t,updated_at=now()
                    WHERE version_id=:v AND state='RUNNING'""",
                st=stage, d=int(done), t=int(total), v=version_id)
    except Exception:
        log.debug("knowledge progress update skipped for %s", version_id, exc_info=True)


def _bump_attempt(ledger, owner, version_id, guard):
    with ledger._tx() as con:
        check(guard, con)
        states = con.run(
            """SELECT d.state,v.state FROM knowledge_versions v
                JOIN knowledge_documents d ON d.id=v.document_id
               WHERE v.id=:v AND d.owner_id=:o FOR UPDATE OF d""",
            v=version_id, o=owner)
        if not states or states[0][0] == "DELETED" or states[0][1] != "ACTIVE":
            return None
        return con.run(
            """INSERT INTO knowledge_ingestions(
                   tenant_id,id,version_id,owner_id,state,stage,attempts)
               VALUES(current_setting('app.tenant_id'),:i,:v,:o,'RUNNING','parse',1)
               ON CONFLICT (version_id) DO UPDATE SET
                   owner_id=EXCLUDED.owner_id, state='RUNNING', stage='parse',
                   attempts=knowledge_ingestions.attempts+1, error=NULL,
                   total_chunks=NULL, progress_chunks=NULL,
                   updated_at=now() RETURNING attempts""",
            i="ing_" + version_id, v=version_id, o=owner)[0][0]


def _load_version(ledger, owner, version_id):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT v.id,v.document_id,d.title,v.seq,v.content,
                      v.content_sha256,v.state,d.application_id,d.end_user_id,
                      d.state,v.embedding_connection_id,v.chunk_size,
                      v.chunk_overlap
                 FROM knowledge_versions v
                 JOIN knowledge_documents d ON d.id=v.document_id
                WHERE v.id=:v AND d.owner_id=:o""",
            v=version_id, o=owner)
        if not rows:
            return None
        r = rows[0]
        return {"id": r[0], "document_id": r[1], "title": r[2], "seq": r[3],
                "content": r[4], "sha256": r[5], "state": r[6],
                "application_id": r[7], "end_user_id": r[8],
                "doc_state": r[9], "embedding_connection_id": r[10],
                "chunk_size": r[11], "chunk_overlap": r[12]}


def _delete_vectors(ids, collection):
    if not ids:
        return
    try:
        ai.delete(ids, name=collection)
    except ai.AiError as exc:
        if exc.status != 404:
            log.warning("could not remove obsolete knowledge vectors: %s", exc)


def _current_attempt(con, owner, version_id, attempt):
    # Lock in document -> ingestion order. Deletion must win over a late ingest.
    states = con.run(
        """SELECT d.state,v.state FROM knowledge_versions v
            JOIN knowledge_documents d ON d.id=v.document_id
           WHERE v.id=:v AND d.owner_id=:o FOR UPDATE OF d""",
        v=version_id, o=owner)
    if not states or states[0][0] == "DELETED" or states[0][1] != "ACTIVE":
        return False
    rows = con.run(
        """SELECT attempts FROM knowledge_ingestions
            WHERE version_id=:v AND owner_id=:o FOR UPDATE""", v=version_id, o=owner)
    return bool(rows and rows[0][0] == attempt)


def ingest(ledger, owner, version_id, guard=None):
    """Stage fresh points, then publish chunk references under the job fence."""
    check(guard)
    version = _load_version(ledger, owner, version_id)
    if version is None:
        raise ValueError("knowledge version not found")
    if version["state"] != "ACTIVE" or version["doc_state"] == "DELETED":
        return {"state": "DELETED"}
    attempt = _bump_attempt(ledger, owner, version_id, guard)
    if attempt is None:
        return {"state": "DELETED"}
    ids = []
    connection_id = version["embedding_connection_id"]
    collection = _collection(connection_id)
    try:
        from . import limits
        lv = limits.resolve(ledger, keys=[
            'knowledge_chunk_max', 'model_embed_timeout_seconds',
            'knowledge_embed_batch_size'])
        embed, embedding_model, dimensions = _embedding_space(
            ledger, owner, connection_id, timeout=lv['model_embed_timeout_seconds'])
        size = int(version.get("chunk_size") or CHUNK_CHARS)
        overlap = version.get("chunk_overlap")
        overlap = CHUNK_OVERLAP if overlap is None else int(overlap)
        size = max(200, min(4000, size))
        overlap = max(0, min(500, overlap, size // 2))
        all_chunks = chunk_text(version["content"], size=size,
                                overlap=overlap, limit=1000000)
        chunk_limit = int(lv['knowledge_chunk_max'])
        chunks = all_chunks[:chunk_limit]
        if not chunks:
            raise ValueError("document has no indexable text")
        omitted = max(0, len(all_chunks) - chunk_limit)
        vectors = []
        batch_size = int(lv['knowledge_embed_batch_size'])
        _progress(ledger, version_id, "index", 0, len(chunks))
        processed = 0
        for start in range(0, len(chunks), batch_size):
            check(guard)
            batch = chunks[start:start + batch_size]
            vectors.extend(embed(batch))
            processed += len(batch)
            _progress(ledger, version_id, "index", processed, len(chunks))
        ids = [str(uuid.uuid4()) for _ in chunks]
        points = [{"id": cid, "vector": vec, "payload": {
            "kind": "knowledge", "owner_id": owner,
            "application_id": version["application_id"],
            "end_user_id": version["end_user_id"],
            "document_id": version["document_id"], "version_id": version_id,
            "chunk_id": cid, "seq": seq, "title": version["title"], "sha256": _sha(text),
        }} for seq, (cid, vec, text) in enumerate(zip(ids, vectors, chunks))]
        check(guard)
        ai.upsert(points, name=collection, dimensions=dimensions)

        retired = None
        with ledger._tx() as con:
            check(guard, con)
            if _current_attempt(con, owner, version_id, attempt):
                retired = [r[0] for r in con.run(
                    "DELETE FROM knowledge_chunks WHERE version_id=:v RETURNING id", v=version_id)]
                offset = 0
                for seq, (cid, text) in enumerate(zip(ids, chunks)):
                    end = offset + len(text)
                    con.run(
                        """INSERT INTO knowledge_chunks(
                               tenant_id,id,version_id,seq,text,sha256,start_offset,end_offset)
                           VALUES(current_setting('app.tenant_id'),:i,:v,:n,:t,:h,:s,:e)""",
                        i=cid, v=version_id, n=seq, t=text, h=_sha(text), s=offset, e=end)
                    offset = end + 1
                _status(ledger, version_id, "READY", "index", connection=con,
                        chunk_count=len(chunks), truncated=bool(omitted), omitted_chunks=omitted,
                        embedding_model=embedding_model, embedding_dim=dimensions,
                        collection=collection)
        if retired is None:
            _delete_vectors(ids, collection)
            return {"state": "SUPERSEDED"}
        _delete_vectors(retired, collection)
        return {"state": "READY", "chunks": len(chunks),
                "truncated": bool(omitted), "omitted_chunks": omitted}
    except LeaseLost:
        # No publish transaction committed on this path. IDs belong to this attempt.
        _delete_vectors(ids, collection)
        raise
    except Exception as exc:
        log.exception("knowledge ingestion failed for %s", version_id)
        # A connection failure at COMMIT may have published the staged IDs.
        # Leave them for reconciliation rather than deleting a possible live reference.
        with ledger._tx() as con:
            check(guard, con)
            if _current_attempt(con, owner, version_id, attempt):
                con.run(
                    """UPDATE knowledge_ingestions SET state='FAILED', stage='index',
                              error=:e, updated_at=now()
                        WHERE version_id=:v AND state='RUNNING'""",
                    e=str(exc)[:1000], v=version_id)
        raise


def delete_document(ledger, owner, document_id, guard=None):
    with ledger._tx() as con:
        check(guard, con)
        versions = con.run(
            """SELECT v.id,v.embedding_connection_id FROM knowledge_versions v
                JOIN knowledge_documents d ON d.id=v.document_id
               WHERE d.id=:d AND d.owner_id=:o AND d.state='DELETED'""",
            d=document_id, o=owner)
        retired = {}
        for version_id, connection_id in versions:
            collection = _collection(connection_id)
            retired.setdefault(collection, []).extend(r[0] for r in con.run(
                "SELECT id FROM knowledge_chunks WHERE version_id=:v", v=version_id))
    for collection, ids in retired.items():
        if not ids:
            continue
        check(guard)
        try:
            ai.delete(ids, name=collection)
        except ai.AiError as exc:
            if exc.status != 404:
                raise

    # A deleted document cannot publish new chunks. Keep its locator IDs until
    # the external cleanup is confirmed, so an interrupted job can retry.
    with ledger._tx() as con:
        check(guard, con)
        for version_id, _ in versions:
            con.run("DELETE FROM knowledge_chunks WHERE version_id=:v", v=version_id)
            con.run("UPDATE knowledge_ingestions SET state='DELETED', "
                    "updated_at=now() WHERE version_id=:v", v=version_id)
    return {"deleted_versions": len(versions)}


def ready_versions(ledger, owner, version_ids):
    return _ready_versions(ledger, owner, version_ids)


def _ready_versions(ledger, owner, version_ids):
    if not version_ids:
        return []
    with ledger._tx() as con:
        rows = con.run(
            """SELECT version_id FROM knowledge_ingestions
                WHERE owner_id=:o AND state='READY'
                  AND version_id = ANY(:ids)""",
            o=owner, ids=list(version_ids))
        return [r[0] for r in rows]


def search(ledger, owner, version_ids, query, application_id=None,
           end_user_id=None, top_k=12):
    """Vector search; returns None when unavailable so caller falls back."""
    if not version_ids:
        return None
    with ledger._tx() as con:
        rows = con.run(
            """SELECT v.id,v.embedding_connection_id
                 FROM knowledge_ingestions i JOIN knowledge_versions v ON i.version_id=v.id
                 JOIN knowledge_documents d ON d.id=v.document_id
                WHERE i.owner_id=:o AND d.owner_id=:o AND i.state='READY'
                  AND v.id=ANY(:ids) AND v.state='ACTIVE' AND d.state!='DELETED'
                  AND d.application_id IS NOT DISTINCT FROM :a::text
                  AND (d.end_user_id IS NULL OR d.end_user_id=:u::text)
                ORDER BY v.id""",
            o=owner, ids=list(version_ids), a=application_id, u=end_user_id if application_id else None)
    spaces = {}
    for version_id, connection_id in rows:
        spaces.setdefault(connection_id, []).append(version_id)
    if not spaces:
        return None
    try:
        groups = []
        for connection_id, versions in spaces.items():
            embed, _, _ = _embedding_space(ledger, owner, connection_id)
            vector = embed([str(query)])[0]
            result = ai.search(
                vector,
                query_filter={"must": [
                    {"key": "kind", "match": {"value": "knowledge"}},
                    {"key": "owner_id", "match": {"value": owner}},
                    {"key": "version_id", "match": {"any": versions}},
                ]},
                limit=top_k, name=_collection(connection_id))
            groups.append(result.get("result") or [])
        # Scores from different encoders are not comparable. Interleave ranks.
        from itertools import zip_longest
        hits = [hit for rank in zip_longest(*groups) for hit in rank if hit is not None]
        if not hits:
            return []
        chunk_ids = [h.get("id") for h in hits]
        with ledger._tx() as con:
            rows = con.run(
                """SELECT c.id,c.version_id,c.seq,c.text,c.sha256,
                          d.id,d.title,d.application_id,d.end_user_id,v.seq,
                          v.content_sha256,v.state,d.state
                     FROM knowledge_chunks c
                     JOIN knowledge_versions v ON v.id=c.version_id
                     JOIN knowledge_documents d ON d.id=v.document_id
                    WHERE c.id = ANY(:ids) AND d.owner_id=:o""",
                ids=chunk_ids, o=owner)
        by_id = {r[0]: r for r in rows}
        out = []
        for hit in hits:
            row = by_id.get(hit.get("id"))
            if not row:
                continue
            (cid, vid, seq, text, sha, doc_id, title, doc_app, doc_user,
             vseq, vsha, vstate, dstate) = row
            if vstate != "ACTIVE" or dstate == "DELETED":
                continue
            if application_id:
                if doc_app != application_id:
                    continue
                if doc_user is not None and doc_user != end_user_id:
                    continue
            else:
                if doc_app is not None or doc_user is not None:
                    continue
            excerpt = text.strip()
            if len(excerpt) > 400:
                excerpt = excerpt[:400] + "..."
            out.append({
                "document_id": doc_id, "version_id": vid, "title": title,
                "version_seq": vseq, "paragraph": seq, "excerpt": excerpt,
                "citation_sha256": sha, "content_sha256": vsha,
                "score": float(hit.get("score") or 0.0),
            })
            if len(out) >= 5:
                break
        return out
    except Exception:
        log.exception("vector knowledge search failed; using lexical fallback")
        return None


def status(ledger, owner, document_id=None, version_id=None):
    clauses = ["i.owner_id=:o"]
    params = {"o": owner}
    if version_id:
        clauses.append("i.version_id=:v")
        params["v"] = version_id
    if document_id:
        clauses.append("v.document_id=:d")
        params["d"] = document_id
    with ledger._tx() as con:
        rows = con.run(
            """SELECT i.version_id,i.state,i.stage,i.attempts,i.error,
                      i.chunk_count,i.updated_at,v.document_id,
                      i.truncated,i.omitted_chunks,i.total_chunks,i.progress_chunks
                 FROM knowledge_ingestions i
                 JOIN knowledge_versions v ON v.id=i.version_id
                WHERE """ + " AND ".join(clauses) + " ORDER BY i.updated_at DESC",
            **params)
        return [{"version_id": r[0], "state": r[1], "stage": r[2],
                 "attempts": r[3], "error": r[4], "chunk_count": r[5],
                 "updated_at": r[6], "document_id": r[7],
                 "truncated": r[8], "omitted_chunks": r[9],
                 "total_chunks": r[10], "progress_chunks": r[11]} for r in rows]
