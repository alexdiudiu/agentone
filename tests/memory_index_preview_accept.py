"""Preview-only real Embedding/Qdrant regression using synthetic resources.

Run explicitly inside the preview API environment. Retains the synthetic owner
and logical tombstones for audit, removes all probe vectors.
"""
import hashlib
import json
import secrets
import time
import uuid
from agentone import ai, config, memory_index
from agentone.capabilities import CapabilityStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger

ledger = Ledger(config.DB_DSN)
assert ledger.current_database() == "agentone_preview"
store = PlatformStore(ledger)
caps = CapabilityStore(ledger)
suffix = uuid.uuid4().hex[:12]
owner = store.create_user("poc-index-" + suffix, token_hash(secrets.token_urlsafe(32)))
ctx = {"owner_id": owner, "agent_id": "poc-index-" + suffix,
       "application_id": None, "end_user_id": None, "session_id": None}
results = {}

def await_index(target, record_id, revision):
    until = time.monotonic() + 90
    while time.monotonic() < until:
        row = memory_index.load(ledger, target, record_id, owner)
        with ledger._tx() as con:
            state = con.run("SELECT index_state FROM " + memory_index._table(target) + " WHERE id=:i",
                            i=record_id)[0][0]
        if state == "INDEXED" and row["revision"] == revision:
            return
        time.sleep(1)
    raise RuntimeError("index did not converge")

item = caps.memory_put(ctx, "long_term", "poc_index_probe", "Synthetic memory index probe")
try:
    await_index("item", item["id"], 1)
    point = memory_index.point_id("item", item["id"], 1)
    assert len(ai.retrieve_points([point]).get("result") or []) == 1
    results["real_embedding_and_upsert"] = True
    ai.delete([point])
    assert not ai.retrieve_points([point]).get("result")
    cursor = ""
    for _ in range(100):
        cursor = memory_index.audit_index_page(ledger, "item", cursor, limit=100)
        if not cursor:
            break
    await_index("item", item["id"], 1)
    assert len(ai.retrieve_points([point]).get("result") or []) == 1
    results["actual_missing_point_repair"] = True

    fact_id = str(uuid.uuid4())
    text = "Synthetic expiry probe"
    with ledger._tx() as con:
        con.run("""INSERT INTO memory_facts
                    (id,owner_id,agent_id,scope,text,state,extractor,content_sha256,
                     index_state,revision,expires_at)
                    VALUES(:i,:o,:g,'long_term',:t,'ACTIVE','poc-probe',:h,
                           'PENDING',1,now()+interval '1 day')""",
                i=fact_id, o=owner, g=ctx["agent_id"], t=text,
                h=hashlib.sha256(text.encode()).hexdigest())
    memory_index.reconcile_pending(ledger)
    await_index("fact", fact_id, 1)
    fact_point = memory_index.point_id("fact", fact_id, 1)
    assert len(ai.retrieve_points([fact_point]).get("result") or []) == 1
    with ledger._tx() as con:
        con.run("UPDATE memory_facts SET expires_at=now()-interval '1 day' WHERE id=:i", i=fact_id)
    assert caps.memory_facts_context(ctx, query=None) == []
    memory_index.expire_facts(ledger)
    await_index("fact", fact_id, 2)
    assert not ai.retrieve_points([fact_point]).get("result")
    with ledger._tx() as con:
        assert con.run("SELECT count(*) FROM memory_events WHERE fact_id=:i AND action='expire'",
                       i=fact_id)[0][0] == 1
    results["actual_expiry_vector_removal_and_audit"] = True
finally:
    caps.memory_delete(ctx, "long_term", "poc_index_probe", expected_revision=1)
    await_index("item", item["id"], 2)
    assert not ai.retrieve_points([memory_index.point_id("item", item["id"], 1)]).get("result")
    results["probe_item_released"] = True
print(json.dumps(results, sort_keys=True))
