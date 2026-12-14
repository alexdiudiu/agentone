"""v65 local contracts: request-scoped tenant context and RLS default.

The _tx() implementation reads app.tenant_id from a thread ContextVar that
api.parse_request() sets from the authenticated principal.  These unit checks
cover the helper semantics (no DB needed); the PostgreSQL RLS isolation and
the cross-tenant end-to-end flows live in test_v65_multitenant_pg.py.
"""
import concurrent.futures
import sys
import threading
import time

sys.path.insert(0, "/Users/sonelu/Documents/ChatGPT/sandbox学习")

from provider import task_ledger as L


def test_request_tenant_set_and_effective():
    token = L.set_request_tenant("tenant-a")
    try:
        assert L._effective_tenant() == "tenant-a"
    finally:
        L.reset_request_tenant(token)
    assert L._effective_tenant() == L.TENANT_ID


def test_explicit_tenant_overrides_context():
    token = L.set_request_tenant("tenant-a")
    try:
        assert L._effective_tenant("tenant-b") == "tenant-b"
        assert L._effective_tenant() == "tenant-a"
    finally:
        L.reset_request_tenant(token)


def test_default_when_no_context():
    assert L._effective_tenant() == L.TENANT_ID
    assert L._effective_tenant(None) == L.TENANT_ID


def test_context_is_thread_isolated_under_concurrency():
    errors = []

    def task(name):
        try:
            tok = L.set_request_tenant("tenant-" + name)
            time.sleep(0.05)  # overlap with sibling tasks
            got = L._effective_tenant()
            if got != "tenant-" + name:
                errors.append("leak: %s saw %s" % (name, got))
            L.reset_request_tenant(tok)
        except Exception as e:  # noqa: BLE001
            errors.append("%s: %s" % (name, e))

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(task, ["a", "b", "c", "d", "e", "f", "g", "h"]))
    assert not errors, errors


def test_tenant_ctx_does_not_leak_into_new_thread():
    token = L.set_request_tenant("tenant-x")
    L.reset_request_tenant(token)
    leaked = []

    def probe():
        leaked.append(L._effective_tenant())

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    assert leaked == [L.TENANT_ID], leaked