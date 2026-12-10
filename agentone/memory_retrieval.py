"""Scoped two-track Memory retrieval; PostgreSQL owns content and visibility."""
import logging
import re

from . import ai, memory_index

log = logging.getLogger("agentone.memory_retrieval")
MIN_SEMANTIC_SCORE = .35  # Current platform BGE-M3 policy, not a conflict threshold.
NEAR_DUPLICATE_THRESHOLD = .85  # Surface review conflicts; never auto-merge.


def terms(query):
    text = str(query or "").lower()[:4096]
    parts = re.findall(r"[a-z0-9_]{2,}|[\u3400-\u9fff]+", text)
    tokens = []
    for part in parts:
        tokens.extend([part] if not re.match(r"[\u3400-\u9fff]", part)
                      else [part[i:i + 2] for i in range(max(1, len(part) - 1))])
    return list(dict.fromkeys(tokens))[:64]


def _mentions(key, query):
    """Exact key mention with ASCII word boundaries.

    A bare substring test would let key ``id`` fire inside ``idea``.  CJK keys
    keep matching because the boundary classes are ASCII-only.
    """
    key = str(key or "").strip().lower()
    if not key:
        return False
    pattern = r"(?<![a-z0-9_])" + re.escape(key) + r"(?![a-z0-9_])"
    return re.search(pattern, query.lower()) is not None


def jaccard(left, right):
    """Deterministic lexical overlap for conflict review, not auto-merge."""
    a, b = set(terms(left)), set(terms(right))
    if not a or not b:
        return 0.
    return len(a & b) / len(a | b)


def scope_sql(ctx):
    """Null is an exact scope, never an instruction to omit a filter."""
    clauses = ["owner_id=:owner", "state='ACTIVE'", "scope=:scope"]
    params = {"owner": ctx["owner_id"],
              "scope": "session" if ctx.get("session_id") else "long_term"}
    for field in ("application_id", "end_user_id", "session_id", "memory_instance_id",
                  "deployment_id", "project_id"):
        clauses.append(field + " IS NOT DISTINCT FROM CAST(:" + field + " AS TEXT)")
        params[field] = ctx.get(field)
    if not ctx.get("memory_instance_id"):
        clauses.append("agent_id=:agent")
        params["agent"] = ctx["agent_id"]
    return " AND ".join(clauses), params


def _rows(con, kind, where, params, tail="", **extra):
    if kind == "item":
        columns = "id,key || ': ' || value,scope,revision,content_sha256,NULL::text,key,provenance"
    else:
        columns = "id,text,scope,revision,content_sha256,source_turn_id,NULL::text,NULL::jsonb"
        where += " AND (expires_at IS NULL OR expires_at>now())"
    return con.run("SELECT " + columns + " FROM memory_" +
                   ("items" if kind == "item" else "facts") + " WHERE " + where + tail,
                   **params, **extra)


def retrieve(ledger, ctx, query, limit=6):
    query = str(query or "").strip()[:4096]
    if not query:
        return []
    limit = max(0, min(int(limit), 20))
    if not limit:
        return []
    where, params = scope_sql(ctx)
    tokens = terms(query)
    rankings, candidates = [], {}
    vector = None
    try:
        vector = ai.embed([query])[0]
    except Exception:
        log.warning("Memory semantic retrieval unavailable; using lexical matches")
    for kind in ("item", "fact"):
        lexical = []
        if tokens:
            column = "key || ' ' || value" if kind == "item" else "text"
            score = ("(SELECT count(*) FROM unnest(CAST(:terms AS text[])) AS term "
                     "WHERE strpos(lower(" + column + "),term)>0)")
            with ledger._tx() as con:
                lexical = _rows(con, kind, where + " AND " + score + ">0", params,
                                " ORDER BY " + score + " DESC,updated_at DESC,id LIMIT 100",
                                terms=tokens)
        lexical_keys = []
        for row in lexical:
            key = (kind, row[0], row[3])
            candidates[key] = row
            lexical_keys.append(key)
        rankings.append((1., lexical_keys, "lexical"))
        if vector is None:
            continue
        must = [{"key": "kind", "match": {"value": kind}},
                {"key": "owner_id", "match": {"value": ctx["owner_id"]}},
                {"key": "state", "match": {"value": "ACTIVE"}},
                {"key": "scope", "match": {"value": params["scope"]}}]
        identity = "memory_instance_id" if ctx.get("memory_instance_id") else "agent_id"
        must.append({"key": identity, "match": {"value": ctx[identity]}})
        for field in ("application_id", "end_user_id", "session_id",
                      "deployment_id", "project_id"):
            if ctx.get(field) is not None:
                must.append({"key": field, "match": {"value": ctx[field]}})
        try:
            points = ai.search(vector, query_filter={"must": must}, limit=40,
                               name=memory_index.active_collection(ledger)).get("result") or []
            ids = list({memory_index.hit_record_id(p) for p in points})
            with ledger._tx() as con:
                rows = _rows(con, kind, where + " AND id=ANY(:ids)", params, ids=ids) if ids else []
            by_id = {r[0]: r for r in rows}
            semantic = []
            for point in points:
                row = by_id.get(memory_index.hit_record_id(point))
                payload = point.get("payload") or {}
                if (row and float(point.get("score") or 0) >= MIN_SEMANTIC_SCORE
                        and memory_index.hit_matches_revision(point, row[3])
                        and payload.get("sha256") == row[4]):
                    key = (kind, row[0], row[3])
                    if key not in semantic:
                        semantic.append(key)
                        candidates[key] = row
            rankings.append((1., semantic, "semantic"))
        except Exception:
            log.warning("Memory vector search unavailable; retaining lexical matches")
    scores, sources = {}, {}
    for weight, ranking, source in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0.) + weight / (60 + rank)
            sources.setdefault(key, []).append(source)
    for key, row in candidates.items():
        if key[0] == "item" and _mentions(row[6], query):
            scores[key] = scores.get(key, 0.) + 2. / 61
            sources.setdefault(key, []).append("exact_key")
    # Rehydrate once more after remote calls: a concurrent delete, update or
    # expiry must not be undone by a previously valid candidate.
    fresh = {}
    with ledger._tx() as con:
        for kind in ("item", "fact"):
            ids = [k[1] for k in candidates if k[0] == kind]
            for row in (_rows(con, kind, where + " AND id=ANY(:ids)", params, ids=ids) if ids else []):
                fresh[(kind, row[0], row[3])] = row
    result = []
    for key in sorted(scores, key=lambda k: (-scores[k], k)):
        row = fresh.get(key)
        if row is None or row[4] != candidates[key][4]:
            continue
        result.append({"kind": key[0], "id": row[0], "text": row[1], "scope": row[2],
                       "revision": row[3], "source_turn_id": row[5],
                       "key": row[6], "provenance": row[7], "rank_score": scores[key],
                       "retrieval_sources": sources[key]})
        if len(result) >= limit:
            break
    return result
