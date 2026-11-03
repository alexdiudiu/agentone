import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .db import Conflict, Store
from .planner import PlanningError, budget, disabled_backends

store = Store()


@asynccontextmanager
async def lifespan(app):
    os.umask(0o077)
    budget()
    disabled_backends()
    store.init()
    from .runtime_configuration import configure
    configure(store)
    credentials = Path(os.environ.get("PROVIDER_USERS", "/run/secrets/users.json"))
    store.seed_users(json.loads(credentials.read_text()))
    yield


app = FastAPI(title="Agent Infra Provider Lab", version="0.12.0", lifespan=lifespan)


def user(authorization: str = Header(default="")):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required")
    digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
    found = store.query("SELECT id,role FROM users WHERE token_hash=?", (digest,))
    if not found:
        raise HTTPException(401, "Invalid token")
    return found[0]


def owned(eid, who):
    rows = store.query("SELECT * FROM infra_executions WHERE id=?", (eid,))
    if not rows or (who["role"] != "admin" and rows[0]["user_id"] != who["id"]):
        raise HTTPException(404, "Execution not found")
    return rows[0]


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_kind: Literal["csv_summary"] = "csv_summary"
    runtime_kind: Literal["container", "microvm", "vm", "auto"] = "container"
    required_isolation: Literal["any", "dedicated_kernel", "full_system"] = "any"
    product_execution_ref: str = Field(default="", max_length=128)
    timeout_seconds: int = Field(default=300, ge=1, le=300, strict=True)
    # 固定任务的有界启动等待，用于取消、排队与 timeout 验证；不接受用户命令。
    startup_delay_seconds: int = Field(default=0, ge=0, le=60, strict=True)


def detail(eid, who):
    row = owned(eid, who)
    row.pop("request_hash")
    row.pop("idem_key")
    saved = json.loads(row.pop("request_json"))
    row["plan"] = saved.pop("_plan", None)
    row["request"] = saved
    leases = store.query("SELECT * FROM runtime_leases WHERE execution_id=? ORDER BY expires_at", (eid,))
    if who["role"] != "admin":
        for lease in leases:
            lease.pop("backend_instance_id", None)
            lease.pop("instance_name", None)
    row["leases"] = leases
    row["jobs"] = store.query("SELECT * FROM runtime_jobs WHERE execution_id=?", (eid,))
    return row


@app.get("/health")
def health():
    beat = store.root / "worker-heartbeat"
    try:
        age = round(max(0, time.time() - float(beat.read_text())), 1)
    except (OSError, ValueError):
        age = None
    return {"status": "ok", "version": "0.12.0", "product_version":"0.3.0", "revision": os.environ.get("PROVIDER_REVISION", "dev"),
            "worker_heartbeat_age": age}


@app.post("/api/v1/executions", status_code=202)
def create(payload: Create, who=Depends(user), idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128)):
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", idempotency_key):
        raise HTTPException(400, "Invalid idempotency key")
    try:
        eid = store.submit(who["id"], payload.model_dump(), idempotency_key)
    except PlanningError as error:
        raise HTTPException(422, str(error))
    except Conflict as error:
        raise HTTPException(409, str(error))
    return detail(eid, who)


@app.get("/api/v1/executions")
def executions(who=Depends(user), limit: int = Query(default=50, ge=1, le=100)):
    if who["role"] == "admin":
        return store.query("SELECT id,user_id,state,error,created_at FROM infra_executions ORDER BY created_at DESC LIMIT ?", (limit,))
    return store.query("SELECT id,state,error,created_at FROM infra_executions WHERE user_id=? ORDER BY created_at DESC LIMIT ?", (who["id"], limit))


@app.get("/api/v1/executions/{eid}")
def execution(eid: str, who=Depends(user)):
    return detail(eid, who)


@app.post("/api/v1/executions/{eid}/cancel")
def cancel(eid: str, who=Depends(user)):
    owned(eid, who)
    store.cancel(eid)
    return detail(eid, who)


@app.get("/api/v1/executions/{eid}/events")
def events(eid: str, after: int = Query(default=0, ge=0), who=Depends(user)):
    owned(eid, who)
    return store.query("SELECT seq,kind,detail,created_at FROM events WHERE execution_id=? AND seq>? ORDER BY seq LIMIT 500", (eid, after))


@app.get("/api/v1/executions/{eid}/artifacts")
def artifacts(eid: str, who=Depends(user)):
    owned(eid, who)
    return store.query("SELECT id,name,size,sha256,created_at FROM artifacts WHERE execution_id=?", (eid,))


@app.get("/api/v1/artifacts/{aid}/download")
def download(aid: str, who=Depends(user)):
    rows = store.query("SELECT * FROM artifacts WHERE id=?", (aid,))
    if not rows:
        raise HTTPException(404, "Artifact not found")
    row = rows[0]
    owned(row["execution_id"], who)
    root = store.root.resolve()
    path = root / row["path"]
    if not path.resolve().is_relative_to(root) or path.is_symlink() or not path.is_file():
        raise HTTPException(404, "Artifact not available")
    return FileResponse(path, filename=row["name"], media_type="application/octet-stream")


@app.get("/api/v1/runtime-capabilities")
def capabilities(who=Depends(user)):
    return [{"runtime_kind": kind, "available": kind not in disabled_backends(), "snapshot": False,
             "network": {"container": "none", "microvm": "deny-all-egress", "vm": "none"}[kind]} for kind in ("container", "microvm", "vm")]


@app.get("/api/v1/admin/runtime-leases")
def leases(who=Depends(user)):
    if who["role"] != "admin":
        raise HTTPException(403, "Admin required")
    return store.query("SELECT * FROM runtime_leases ORDER BY expires_at DESC LIMIT 200")


@app.get("/api/v1/admin/capacity")
def capacity(who=Depends(user)):
    if who["role"] != "admin":
        raise HTTPException(403, "Admin required")
    return store.capacity()


from .agent_api import make_router
app.include_router(make_router(store, user, detail))

from .product_api import make_router as product_router
app.include_router(product_router(store, user, detail))

from .conversation_api import make_router as conversation_router
app.include_router(conversation_router(store, user))

from .infra_registry_api import make_router as infra_registry_router
app.include_router(infra_registry_router(store, user))

from .harness_api import make_router as harness_router
app.include_router(harness_router(store, user))

from .long_memory_api import make_router as long_memory_router
app.include_router(long_memory_router(store, user))

from .harness_definitions_api import make_router as harness_definitions_router
app.include_router(harness_definitions_router(store, user))

from .deployments_api import make_router as deployments_router
app.include_router(deployments_router(store,user))

from .skills_api import make_router as skills_router
app.include_router(skills_router(store, user))

from .knowledge_api import make_router as knowledge_router
app.include_router(knowledge_router(store,user))
