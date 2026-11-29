"""Preview-only real Embedding/Qdrant acceptance for two-track retrieval + TTL.

Run inside the preview API pod. Synthetic owner only; logical tombstones and
audit rows are retained, all probe vectors are removed.
"""
import hashlib
import json
import secrets
import time
import uuid

from agentone import ai, config, memory_engine, memory_index, memory_retrieval
from agentone.capabilities import CapabilityStore, budget_memory_facts
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger

ledger = Ledger(config.DB_DSN)
assert ledger.current_database() == "agentone_preview"
store = PlatformStore(ledger)
caps = CapabilityStore(ledger)
suffix = uuid.uuid4().hex[:12]
owner = store.create_user("poc-retrieval-" + suffix, token_hash(secrets.token_urlsafe(32)))
agent_id = "poc-retrieval-" + suffix
session_id = "poc-session-" + suffix
app_id = "poc-app-" + suffix
ctx = {"owner_id": owner, "agent_id": agent_id, "application_id": None,
       "end_user_id": None, "session_id": None}
ctx_app = dict(ctx, application_id=app_id)
ctx_session = dict(ctx, session_id=session_id)
query = "retrieval_probe: teal bicycles preferred"
results = {}
removed_points = []


def await_index(target, record_id, revision):
    until = time.monotonic() + 120
    while time.monotonic() < until:
        with ledger._tx() as con:
            row = con.run(
                "SELECT index_state,revision FROM " + memory_index._table(target)
                + " WHERE id=:i AND owner_id=:o", i=record_id, o=owner)
        if row and row[0][0] == "INDEXED" and int(row[0][1]) == revision:
            return
        time.sleep(1)
    raise RuntimeError("index did not converge for %s/%s" % (target, record_id))


def points_for(record_id):
    return [memory_index.point_id("item", record_id, r) for r in (1, 2, 3)]


item = None
item_app = None
fact_id = None
item = caps.memory_put(ctx, "long_term", "retrieval_probe",
                       "Teal bicycles are preferred for the synthetic retrieval probe")
item_app = caps.memory_put(ctx_app, "long_term", "retrieval_probe",
                           "App scoped teal bicycles probe")
try:
    await_index("item", item["id"], 1)
    await_index("item", item_app["id"], 1)

    fact_id = str(uuid.uuid4())
    fact_text = "Teal bicycles are preferred for the synthetic retrieval probe"
    engine = memory_engine.PgFactStore(
        ledger, scope={"owner_id": owner, "agent_id": agent_id,
                       "session_id": session_id, "scope": "session"},
        collection=config.MEMORY_COLLECTION)
    engine.insert([None], [{"data": fact_text,
                          "hash": hashlib.sha256(fact_text.encode()).hexdigest()}],
                  [fact_id])
    with ledger._tx() as con:
        delta = con.run(
            """SELECT EXTRACT(EPOCH FROM expires_at-created_at),state,scope
                 FROM memory_facts WHERE id=:i""", i=fact_id)[0]
    assert delta[1] == "CANDIDATE" and delta[2] == "session", delta
    assert abs(float(delta[0]) - 7 * 86400) < 5, delta
    results["session_candidate_ttl_7d"] = True

    accepted = caps.memory_fact_decide(owner, fact_id, "accept", "poc-probe")
    assert accepted["state"] == "ACTIVE"
    await_index("fact", fact_id, accepted["revision"])
    with ledger._tx() as con:
        ttl = con.run("SELECT EXTRACT(EPOCH FROM expires_at-now()) "
                      "FROM memory_facts WHERE id=:i", i=fact_id)[0][0]
    assert ttl and float(ttl) > 6 * 86400, ttl
    results["accepted_fact_keeps_ttl"] = True

    point = ai.retrieve_points(
        [memory_index.point_id("fact", fact_id, accepted["revision"])],
        name=memory_index.active_collection(ledger)).get("result") or []
    assert len(point) == 1
    results["real_vector_point_revision"] = accepted["revision"]

    session_out = caps.memory_context(ctx_session, limit=6, query=query)
    fact_hit = next((r for r in session_out if r["kind"] == "fact"
                     and r["id"] == fact_id), None)
    assert fact_hit, session_out
    assert fact_hit["revision"] == accepted["revision"]
    assert "semantic" in fact_hit["retrieval_sources"], fact_hit
    assert not any(r["id"] == item["id"] for r in session_out)
    results["session_fact_semantic_hit"] = fact_hit["retrieval_sources"]

    long_out = caps.memory_context(ctx, limit=6, query=query)
    item_hit = next((r for r in long_out if r["kind"] == "item"
                     and r["id"] == item["id"]), None)
    assert item_hit, long_out
    assert "exact_key" in item_hit["retrieval_sources"], item_hit
    assert not any(r["id"] == item_app["id"] for r in long_out)
    assert not any(r["kind"] == "fact" for r in long_out)
    results["long_term_item_exact_key_and_null_isolation"] = item_hit["retrieval_sources"]

    app_out = caps.memory_context(ctx_app, limit=6, query=query)
    assert [r["id"] for r in app_out if r["kind"] == "item"] == [item_app["id"]]
    results["application_exact_isolation"] = True

    with ledger._tx() as con:
        con.run("UPDATE memory_facts SET expires_at=now()-interval '1 minute' "
                "WHERE id=:i", i=fact_id)
    expired_view = caps.memory_context(ctx_session, limit=6, query=query)
    assert not any(r["id"] == fact_id for r in expired_view)
    assert memory_index.expire_facts(ledger) >= 1
    await_index("fact", fact_id, accepted["revision"] + 1)
    removed = ai.retrieve_points(
        [memory_index.point_id("fact", fact_id, accepted["revision"])],
        name=memory_index.active_collection(ledger)).get("result") or []
    assert not removed
    with ledger._tx() as con:
        events = con.run("SELECT count(*) FROM memory_events "
                         "WHERE fact_id=:i AND action='expire'", i=fact_id)[0][0]
    assert events == 1
    results["expiry_hides_fact_and_removes_vector"] = True

    original = memory_retrieval.ai.embed

    def broken(_texts):
        raise RuntimeError("synthetic embedding outage")

    memory_retrieval.ai.embed = broken
    try:
        lexical = caps.memory_context(ctx, limit=6, query=query)
    finally:
        memory_retrieval.ai.embed = original
    fallback = next(r for r in lexical if r["kind"] == "item" and r["id"] == item["id"])
    assert "lexical" in fallback["retrieval_sources"], fallback
    assert "semantic" not in fallback["retrieval_sources"], fallback
    results["embedding_outage_lexical_fallback"] = True

    budgeted = budget_memory_facts(session_out + long_out + app_out)
    assert sum(len(r["text"]) for r in budgeted) <= 2000
    results["combined_budget_2000"] = True
finally:
    for probe, ctx_scope in ((item, ctx), (item_app, ctx_app)):
        if not probe:
            continue
        with ledger._tx() as con:
            row = con.run("SELECT revision,state FROM memory_items WHERE id=:i",
                          i=probe["id"])
        current = row[0] if row else None
        if current and current[1] == "ACTIVE":
            caps.memory_delete(ctx_scope, "long_term", "retrieval_probe",
                               expected_revision=current[0])
            await_index("item", probe["id"], current[0] + 1)
        ids = points_for(probe["id"])
        ai.delete(ids, name=memory_index.active_collection(ledger))
        removed_points.extend(ids)
    if fact_id:
        ai.delete([memory_index.point_id("fact", fact_id, r) for r in (1, 2, 3, 4)],
                  name=memory_index.active_collection(ledger))
    results["probe_vectors_removed"] = True
print(json.dumps(results, sort_keys=True))
