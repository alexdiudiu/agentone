"""v55 admission promoter: durable waiting turns, bounded by DB locks."""
import logging
import time

from . import config

log = logging.getLogger("agentone.admission")


def promote_once(ledger, product=None, store=None, limit=10):
    from .product import ProductStore
    from .store import PlatformStore
    from .turn_queue import enqueue_turn
    product = product or ProductStore(ledger)
    store = store or PlatformStore(ledger)
    expired = product.expire_waiting()
    promoted = []
    # When the global flag is turned off, existing waiting turns are drained
    # through the legacy path instead of being stranded forever.
    forced = not config.SERVICE_ADMISSION
    for row in product.promote_waiting(limit=limit, force=forced):
        session = product.get_session(row["owner_id"], row["session_id"])
        if not session:
            product.finish_turn(row["turn_id"], "FAILED",
                                error="ADMISSION_SESSION_MISSING")
            continue
        agent = store.get_agent(row["owner_id"], session["agent_id"])
        if not agent:
            product.finish_turn(row["turn_id"], "FAILED",
                                error="ADMISSION_AGENT_MISSING")
            continue
        try:
            job = enqueue_turn(ledger, product, agent, session,
                               row["turn_id"], actor="system:admission")
        except Exception as exc:
            product.finish_turn(row["turn_id"], "FAILED",
                                error=("ADMISSION_ENQUEUE_FAILED: "
                                       + str(exc))[:500])
            log.warning("admission enqueue failed for %s", row["turn_id"],
                        exc_info=True)
            continue
        promoted.append({**row, "job": job})
    return {"expired": expired, "promoted": promoted}


def loop(ledger, interval=None):
    interval = interval or config.ADMISSION_POLL_SECONDS
    while True:
        try:
            promote_once(ledger)
        except Exception:
            log.exception("admission promotion pass failed")
        time.sleep(interval)
