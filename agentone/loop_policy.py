"""Durable approval gate for starting a turn, before any runtime effect."""
import json
import time
import uuid

from . import config, loop_budget
from .policy import PLATFORM_POLICY_KEY, PolicyStore, context_sha
from .product import ProductError


def gate_claim(product, job, payload, worker):
    ledger = product.ledger
    policies = PolicyStore(ledger)
    job_id, tenant, fence = job["id"], job["tenant_id"], job["fence_token"]
    with ledger._tx() as con:
        ledger._require_owner(con, job_id, worker, fence)
        rows = con.run(
            """SELECT t.id,t.owner_id,t.state,t.loop_approval_id,s.state,
                      s.agent_id,s.deployment_id,t.application_id,t.end_user_id,v.capabilities
                 FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                 JOIN agent_versions v ON v.id=s.version_id
                WHERE t.job_id=:j AND t.id=:t FOR UPDATE OF t""",
            j=job_id, t=payload.get("turn_id"))
        if not rows or rows[0][2] not in ("QUEUED", "RUNNING", "RECOVERING"):
            ledger.cancel_job(job_id, connection=con)
            return False
        turn, owner, _, prior, session_state, agent, deployment, app, end_user, capabilities = rows[0]

        def stop(reason):
            ledger.cancel_job(job_id, tenant=owner, connection=con)
            product.finish_turn_in_transaction(con, turn, "FAILED", error=reason)
            con.run("""UPDATE agent_executions SET state='FAILED',updated_at=now()
                        WHERE job_id=:j AND state IN ('QUEUED','RUNNING','RECOVERING')""",
                    j=job_id)
            return False

        deadline = payload.get("hard_deadline_at")
        if session_state != "ACTIVE" or (deadline is not None and time.time() >= deadline):
            return stop("Loop session closed or deadline exceeded")

        # Use the same version locks as platform and tenant activation. They are
        # held through the decision and the transition out of CLAIMED.
        for scope in (PLATFORM_POLICY_KEY, tenant):
            con.run("SELECT pg_advisory_xact_lock_shared(hashtext(:key))",
                    key="policy:" + scope + ":loop")
        subject = {"tenant_id": tenant, "owner_id": owner, "agent_id": agent,
                   "application_id": app, "end_user_id": end_user,
                   "actor": "workload", "roles": ["workload"]}
        resource = {"kind": "loop", "deployment_id": deployment,
                    "runtime_kind": payload.get("runtime_kind")}
        context = {"turn_id": turn}
        decision = policies.evaluate(tenant, layer="loop", action="loop.execute",
                                     resource=resource, subject=subject, context=context)
        versions = {"platform": decision["platform_policy_version"],
                    "tenant": decision["policy_version"]}
        decision_id = "decision-" + uuid.uuid4().hex[:20]

        policy_meta = {key: decision.get(key) for key in (
            "policy_set_id", "policy_set_version", "policy_set_name",
            "binding_id", "binding_target_kind", "binding_target_id",
            "binding_target_detail")}
        policy_stamp = None
        if decision.get("binding_id"):
            policy_stamp = [decision.get("binding_id"),
                            decision.get("policy_set_id"),
                            decision.get("policy_set_version")]

        def record(approval=None):
            policies.record_decision(
                tenant_id=tenant, owner_id=owner, job_id=job_id, subject=subject,
                resource=resource, action="loop.execute", context=context,
                decision=decision["decision"], reason=decision["reason"],
                policy_version=versions["tenant"], platform_policy_version=versions["platform"],
                policy_scope=decision["policy_scope"], rule_id=decision["rule_id"],
                decision_id=decision_id, approval_id=approval, layer="loop",
                connection=con, **policy_meta)

        if decision["decision"] == "DENY":
            record()
            return stop("Loop denied by policy: " + decision["reason"])
        if decision["decision"] == "ALLOW":
            record()
            loop_budget.start(con, job_id, payload, capabilities)
            ledger.start(job_id, worker, fence, connection=con)
            return True

        if prior:
            approvals = con.run(
                """SELECT state,payload,expires_at<=clock_timestamp() FROM tool_approvals
                    WHERE id=:i AND parent_job_id=:j AND kind='loop'""",
                i=prior, j=job_id)
            if approvals:
                state, body, stale = approvals[0]
                if state in ("REJECTED", "EXPIRED", "CANCELLED") or stale:
                    return stop("Loop approval is no longer valid")
                if (state == "APPROVED" and body.get("versions") == versions
                        and body.get("policy_stamp") == policy_stamp):
                    record(prior)
                    loop_budget.start(con, job_id, payload, capabilities)
                    ledger.start(job_id, worker, fence, connection=con)
                    return True

        approval_id = str(uuid.uuid4())
        binding = {"turn_id": turn, "layer": "loop", "versions": versions,
                   "decision_id": decision_id, "reason": decision["reason"],
                   **{key: value for key, value in policy_meta.items()
                      if value is not None},
                   **({"policy_stamp": policy_stamp} if policy_stamp else {})}
        con.run(
            """INSERT INTO tool_approvals(tenant_id,id,owner_id,parent_job_id,kind,
                       payload,payload_sha,expires_at)
               VALUES(:tenant,:i,:o,:j,'loop',(:p)::jsonb,:h,
                      LEAST(now()+make_interval(secs => :ttl),
                            to_timestamp(CAST(:deadline AS DOUBLE PRECISION))))""",
            tenant=tenant, i=approval_id, o=owner, j=job_id,
            p=json.dumps(binding), h=context_sha({"turn": turn, "versions": versions}),
            deadline=deadline,
            ttl=config.APPROVAL_TTL_SECONDS)
        con.run("UPDATE agent_turns SET loop_approval_id=:a,state='QUEUED' WHERE id=:t",
                a=approval_id, t=turn)
        record(approval_id)
        ledger.park_for_approval(job_id, worker, fence, connection=con)
    return False


def decide(product, con, approval_id, owner, action, actor, job_id):
    job = con.run(
        """SELECT state,not_before='infinity' FROM ledger_jobs
            WHERE id=:j AND tenant=:o FOR UPDATE""", j=job_id, o=owner)
    turn = con.run(
        """SELECT id,state,loop_approval_id FROM agent_turns
            WHERE job_id=:j AND owner_id=:o FOR UPDATE""", j=job_id, o=owner)
    if (not job or tuple(job[0]) != ("QUEUED", True) or not turn
            or turn[0][1] != "QUEUED" or turn[0][2] != approval_id):
        raise ProductError("Loop is no longer waiting for this approval")
    rows = con.run(
        """SELECT state,expires_at<=clock_timestamp(),payload FROM tool_approvals
            WHERE id=:i AND owner_id=:o FOR UPDATE""", i=approval_id, o=owner)
    if not rows or rows[0][0] != "PENDING":
        raise ProductError("approval already decided")
    if action == "expire" and not rows[0][1]:
        raise ProductError("approval is not expired")
    if action == "approve":
        payload = rows[0][2]
        if isinstance(payload, str):
            payload = json.loads(payload or "{}")
        stamp = (payload or {}).get("policy_stamp")
        if stamp and len(stamp) == 3:
            current = PolicyStore(product.ledger).current_binding(owner, stamp[0])
            if current != (stamp[1], stamp[2]):
                raise ProductError("policy changed; approval is no longer valid")
    state = "EXPIRED" if rows[0][1] else ("APPROVED" if action == "approve" else "REJECTED")
    con.run("""UPDATE tool_approvals SET state=:s,decided_by=:a,decided_at=now()
                WHERE id=:i""", s=state, a=actor, i=approval_id)
    if state == "APPROVED":
        if not product.ledger.release_approval_wait(job_id, connection=con):
            raise ProductError("Loop is no longer waiting for approval")
    else:
        product.ledger.cancel_job(job_id, tenant=owner, connection=con)
        product.finish_turn_in_transaction(
            con, turn[0][0], "FAILED", error="Loop approval " + state.lower())
        con.run("""UPDATE agent_executions SET state='FAILED',updated_at=now()
                    WHERE job_id=:j AND state='QUEUED'""", j=job_id)
    return {"id": approval_id, "state": state, "kind": "loop"}


def expire_waiting(product):
    with product.ledger._tx() as con:
        rows = con.run(
            """SELECT a.id,a.owner_id,a.parent_job_id FROM tool_approvals a
                 JOIN ledger_jobs j ON j.id=a.parent_job_id
                WHERE a.kind='loop' AND a.state='PENDING' AND a.expires_at<=clock_timestamp()
                  AND j.state='QUEUED' AND j.not_before='infinity'
                ORDER BY a.expires_at LIMIT 100""")
    for approval, owner, job in rows:
        try:
            with product.ledger._tx() as con:
                decide(product, con, approval, owner, "expire", "reconciler", job)
        except ProductError:
            # A concurrent user decision or cancellation won the job lock.
            continue
