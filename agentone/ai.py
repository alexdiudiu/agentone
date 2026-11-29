"""HTTP clients for the self-hosted embedder and Qdrant.

Both are plain REST services in the agentone-ai namespace; no client library is
added to the runtime image.  Failures are raised so the ledger can retry.
"""
import json
import time
import urllib.error
import urllib.request

from . import config


def _request(method, url, body=None, timeout=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"})
    attempts = 3
    last = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(
                    request, timeout=timeout or config.AI_TIMEOUT_SECONDS) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            # Qdrant reports an existing collection as an error on PUT; let the
            # caller decide based on the status code.
            raw = exc.read(2000)
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"error": raw.decode(errors="replace")}
            if exc.code in (400, 404, 409):
                raise AiError(exc.code, payload)
            last = exc
        except Exception as exc:
            last = exc
        if attempt < attempts - 1:
            time.sleep(0.5 * (attempt + 1))
    raise AiError(None, {"error": str(last)})


class AiError(RuntimeError):
    def __init__(self, status, payload):
        super().__init__("ai request failed: %s %s" % (status, payload))
        self.status = status
        self.payload = payload


def embed(texts):
    body = _request("POST", config.EMBED_URL.rstrip("/") + "/api/embed",
                    {"model": "bge-m3", "input": list(texts)})
    vectors = body.get("embeddings") or []
    if len(vectors) != len(texts):
        raise AiError(None, {"error": "embedding count mismatch"})
    for vector in vectors:
        if len(vector) != config.MEMORY_EMBED_DIM:
            raise AiError(None, {"error": "embedding dimension mismatch"})
    return vectors


def ensure_collection(name=None, dimensions=None):
    name = name or config.MEMORY_COLLECTION
    url = "%s/collections/%s" % (config.QDRANT_URL.rstrip("/"), name)
    try:
        _request("PUT", url, {
            "vectors": {"size": dimensions or config.MEMORY_EMBED_DIM, "distance": "Cosine"}})
    except AiError as exc:
        if exc.status != 409:
            raise
    return name


def upsert(points, name=None, dimensions=None):
    """points: [{"id", "vector", "payload"}]"""
    name = ensure_collection(name, dimensions)
    url = "%s/collections/%s/points?wait=true" % (
        config.QDRANT_URL.rstrip("/"), name)
    return _request("PUT", url, {"points": list(points)})


def delete(ids, name=None):
    name = name or config.MEMORY_COLLECTION
    url = "%s/collections/%s/points/delete?wait=true" % (
        config.QDRANT_URL.rstrip("/"), name)
    return _request("POST", url, {"points": list(ids)})


def delete_collection(name=None):
    name = name or config.MEMORY_COLLECTION
    url = "%s/collections/%s" % (config.QDRANT_URL.rstrip("/"), name)
    try:
        return _request("DELETE", url)
    except AiError as exc:
        if exc.status == 404:
            return {"result": True, "already_missing": True}
        raise


def search(vector, query_filter=None, limit=8, name=None):
    name = name or config.MEMORY_COLLECTION
    url = "%s/collections/%s/points/search" % (
        config.QDRANT_URL.rstrip("/"), name)
    body = {"vector": list(vector), "limit": int(limit), "with_payload": True}
    if query_filter:
        body["filter"] = query_filter
    return _request("POST", url, body)


def collection_exists(name=None):
    name = name or config.MEMORY_COLLECTION
    try:
        _request("GET", "%s/collections/%s" % (
            config.QDRANT_URL.rstrip("/"), name))
        return True
    except AiError as exc:
        if exc.status == 404:
            return False
        raise


def retrieve_points(ids, name=None):
    name = name or config.MEMORY_COLLECTION
    url = "%s/collections/%s/points" % (config.QDRANT_URL.rstrip("/"), name)
    return _request("POST", url, {
        "ids": list(ids), "with_payload": True, "with_vector": False,
    })
