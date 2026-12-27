"""Environment configuration for the Phase 1 platform."""
import os
import math
import socket


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default



def _seconds(name, default):
    try:
        value = float(os.environ.get(name, default))
        return value if math.isfinite(value) and value > 0 else default
    except (TypeError, ValueError):
        return default


def _price(name, default):
    """USD per 1M tokens for the cost-estimate view; 0 = 未配置单价."""
    try:
        value = float(os.environ.get(name, default))
        if math.isfinite(value) and value >= 0:
            return value
    except (TypeError, ValueError):
        pass
    return default


CLAIM_IDLE_SECONDS = _seconds("AGENTONE_CLAIM_IDLE_SECONDS", 0.2)
CONTAINER_POLL_SECONDS = _seconds("AGENTONE_CONTAINER_POLL_SECONDS", 0.5)

DB_DSN = os.environ.get("AGENTONE_DB_DSN", "")
RUNTIME_NAMESPACE = os.environ.get("AGENTONE_RUNTIME_NAMESPACE", "agentone-runtime")
LEASE_SECONDS = _int("AGENTONE_LEASE_SECONDS", 60)
HEARTBEAT_SECONDS = max(5, LEASE_SECONDS // 3)
TASK_TIMEOUT_SECONDS = _int("AGENTONE_TASK_TIMEOUT_SECONDS", 300)
VM_BOOT_SECONDS = _int("AGENTONE_VM_BOOT_SECONDS", 150)
MAX_OUTPUT_BYTES = _int("AGENTONE_MAX_OUTPUT_BYTES", 65536)
WORKER_ID = os.environ.get("AGENTONE_WORKER_ID") or socket.gethostname()
ADMIN_USER = os.environ.get("AGENTONE_ADMIN_USER", "admin")
ADMIN_TOKEN = os.environ.get("AGENTONE_ADMIN_TOKEN", "")
# Tenant is the deployment/organization boundary; owner stays the user who
# owns a resource. Single-tenant deployments use the default tenant and the
# value is safe to change before a multi-tenant rollout adds membership tables.
TENANT_ID = os.environ.get("AGENTONE_TENANT_ID", "default")
# Workload credentials: HMAC key for per-task data API tokens.  Falls back to
# the admin token so the API and worker share a secret without extra wiring.
WORKLOAD_KEY = os.environ.get("AGENTONE_WORKLOAD_KEY") or ADMIN_TOKEN
WORKLOAD_TOKEN_TTL = _int("AGENTONE_WORKLOAD_TOKEN_TTL", 900)
DATA_API_URL = os.environ.get(
    "AGENTONE_DATA_API_URL",
    "http://agentone-api.agentone-system.svc.cluster.local:80",
)

EMBED_URL = os.environ.get(
    "AGENTONE_EMBED_URL",
    "http://agentone-embedder.agentone-ai.svc.cluster.local:11434",
)
QDRANT_URL = os.environ.get(
    "AGENTONE_QDRANT_URL",
    "http://agentone-qdrant.agentone-ai.svc.cluster.local:6333",
)
MEMORY_COLLECTION = os.environ.get(
    "AGENTONE_MEMORY_COLLECTION", "mem_bge_m3_1024_v1")
KNOWLEDGE_COLLECTION = os.environ.get(
    "AGENTONE_KNOWLEDGE_COLLECTION", "kb_bge_m3_1024_v1")
MEMORY_EMBED_DIM = _int("AGENTONE_MEMORY_EMBED_DIM", 1024)
AI_TIMEOUT_SECONDS = _int("AGENTONE_AI_TIMEOUT_SECONDS", 30)

CONTAINER_IMAGE = os.environ.get(
    "AGENTONE_CONTAINER_IMAGE",
    "docker.m.daocloud.io/library/busybox:1.37.0",
)

CUBE_API_URL = os.environ.get(
    "CUBE_API_URL", "http://cube-api.cube-system.svc.cluster.local:3000"
)
CUBE_SANDBOX_DOMAIN = os.environ.get("CUBE_SANDBOX_DOMAIN", "cube.agentone.test")
CUBE_PROXY_NODE_IP = os.environ.get("CUBE_PROXY_NODE_IP", "172.16.3.11")
CUBE_PROXY_PORT = _int("CUBE_PROXY_PORT_HTTP", 30080)
S3_ENDPOINT = os.environ.get(
    "S3_ENDPOINT", "http://ceph-rgw.ceph-csi.svc.cluster.local"
)
S3_ACCESS_KEY = os.environ.get("AWS_ACCESS_KEY_ID", "")
S3_SECRET_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "")
FILES_STORAGE_CLASS = os.environ.get("AGENTONE_FILES_STORAGE_CLASS", "cephfs-rwx")

CUBE_TEMPLATE_ID = os.environ.get(
    "CUBE_TEMPLATE_ID", "tpl-7b9d9fccb83c4b9b8e070f92"
)

# Unified egress: agents have no direct internet.  Every runtime is handed the
# allow-listing proxy (Squid) through HTTP(S)_PROXY; traffic to cluster and
# node-local ranges bypasses it.  Containers/VMs use the ClusterIP Service;
# microVMs use the node NodePort because their network may not route ClusterIPs.
EGRESS_PROXY = os.environ.get(
    "AGENTONE_EGRESS_PROXY",
    "http://agentone-egress-proxy.agentone-system.svc.cluster.local:3128",
)
EGRESS_PROXY_MICROVM = os.environ.get(
    "AGENTONE_EGRESS_PROXY_MICROVM",
    "http://%s:%s" % (CUBE_PROXY_NODE_IP, os.environ.get("AGENTONE_EGRESS_NODEPORT", "31280")),
)
# microVM egress is forced through the same Squid: Cube's per-sandbox policy
# allows only the node NodePort and the DNS resolvers, and denies the rest.
# Only the proxy NodePort is allowed; the guest does not resolve names itself
# (HTTP(S) proxies carry the host name), so public DNS is not opened either.
CUBE_EGRESS_ALLOW = os.environ.get(
    "AGENTONE_CUBE_EGRESS_ALLOW", "%s/32" % CUBE_PROXY_NODE_IP).split(",")
EGRESS_NO_PROXY = os.environ.get(
    "AGENTONE_EGRESS_NO_PROXY",
    "localhost,127.0.0.1,.svc,.cluster.local,10.96.0.0/12,10.244.0.0/16,"
    "10.64.0.0/12,172.16.3.0/24,172.16.3.11",
)


# Batch A product execution image (Python available in every runtime).
AGENT_IMAGE = os.environ.get("AGENTONE_AGENT_IMAGE", "agentone/phase1:p3-hardening-v4")
TENANT_SESSION_TTL = int(os.environ.get("AGENTONE_TENANT_SESSION_TTL", "14400"))
MODEL_BASE_URL = os.environ.get("AGENTONE_MODEL_BASE_URL", "")
MODEL_NAME = os.environ.get("AGENTONE_MODEL_NAME", "")
MODEL_KEY = os.environ.get("AGENTONE_MODEL_KEY", "")
MODEL_PROVIDER = os.environ.get("AGENTONE_MODEL_PROVIDER", "anthropic")
# Envelope key for saved model API keys.
MODEL_KEK = os.environ.get("AGENTONE_MODEL_KEK", "")
MODEL_LOCAL_ORIGIN = "http://agentone-vllm.agentone-ai.svc.cluster.local:8000"
MODEL_ALLOWED_ORIGINS = tuple(
    item.strip() for item in os.environ.get("AGENTONE_MODEL_ALLOWED_ORIGINS", "").split(",")
    if item.strip()
)
MODEL_CONNECT_TIMEOUT_SECONDS = _int("AGENTONE_MODEL_CONNECT_TIMEOUT_SECONDS", 15)
MODEL_STREAM_MAX_BYTES = max(256 * 1024, _int("AGENTONE_MODEL_STREAM_MAX_BYTES", 2 * 1024 * 1024))
MODEL_STREAM_MAX_LINE_BYTES = max(4096, _int("AGENTONE_MODEL_STREAM_MAX_LINE_BYTES", 256 * 1024))
MODEL_RESULT_MAX_BYTES = max(80_000, _int("AGENTONE_MODEL_RESULT_MAX_BYTES", 262144))
MODEL_MAX_TOKENS = max(256, min(32768, _int("AGENTONE_MODEL_MAX_TOKENS", 8192)))
MODEL_REQUEST_MAX_BYTES = max(160_000, _int("AGENTONE_MODEL_REQUEST_MAX_BYTES", 2 * 1024 * 1024))
MODEL_TEXT_MAX_CHARS = max(4000, _int("AGENTONE_MODEL_TEXT_MAX_CHARS", 128000))
INPUT_MAX_BYTES = max(1024, _int("AGENTONE_INPUT_MAX_BYTES", 65536))
GUEST_WRITE_FILE_MAX_BYTES = max(8000, _int("AGENTONE_GUEST_WRITE_FILE_MAX_BYTES", 1024 * 1024))
GUEST_READ_FILE_MAX_CHARS = max(4000, _int("AGENTONE_GUEST_READ_FILE_MAX_CHARS", 65536))
CODE_OUTPUT_MAX_BYTES = max(8000, _int("AGENTONE_CODE_OUTPUT_MAX_BYTES", 65536))
WORKSPACE_FILE_MAX_BYTES = max(512 * 1024, _int("AGENTONE_WORKSPACE_FILE_MAX_BYTES", 8 * 1024 * 1024))
WORKSPACE_COMMIT_MAX_BYTES = max(4 * 1024 * 1024, _int("AGENTONE_WORKSPACE_COMMIT_MAX_BYTES", 64 * 1024 * 1024))
WORKSPACE_COMMIT_MAX_FILES = max(1, _int("AGENTONE_WORKSPACE_COMMIT_MAX_FILES", 64))
WORKSPACE_CONTEXT_MAX_BYTES = max(8 * 1024 * 1024, _int("AGENTONE_WORKSPACE_CONTEXT_MAX_BYTES", 64 * 1024 * 1024))
PROJECT_FILE_MAX_BYTES = max(8 * 1024 * 1024, _int("AGENTONE_PROJECT_FILE_MAX_BYTES", 64 * 1024 * 1024))
TOOL_SESSION_INPUTS_MAX_FILES = max(1, _int("AGENTONE_TOOL_SESSION_INPUTS_MAX_FILES", 16))
TOOL_OUTPUT_MAX_FILES = max(1, _int("AGENTONE_TOOL_OUTPUT_MAX_FILES", 32))
SKILL_CONTENT_MAX_BYTES = max(4000, _int("AGENTONE_SKILL_CONTENT_MAX_BYTES", 100000))
SKILL_PARAMETERS_MAX_BYTES = max(1024, _int("AGENTONE_SKILL_PARAMETERS_MAX_BYTES", 50000))
SKILL_PACKAGE_MAX_BYTES = max(262144, _int("AGENTONE_SKILL_PACKAGE_MAX_BYTES", 5 * 1024 * 1024))
SKILL_PACKAGE_MAX_FILES = max(1, _int("AGENTONE_SKILL_PACKAGE_MAX_FILES", 50))
MODEL_EMBED_TIMEOUT_SECONDS = _int("AGENTONE_EMBED_TIMEOUT_SECONDS", 240)
KNOWLEDGE_EMBED_BATCH_SIZE = max(1, min(64, _int("AGENTONE_KNOWLEDGE_EMBED_BATCH_SIZE", 4)))
APPLICATION_HTTP_REQUESTS_PER_MINUTE = max(
    1, _int("AGENTONE_APPLICATION_HTTP_REQUESTS_PER_MINUTE", 120))
ENDPOINT_PUBLIC_URL = os.environ.get("AGENTONE_ENDPOINT_PUBLIC_URL", "")
DATA_API_URL_MICROVM = os.environ.get(
    "AGENTONE_DATA_API_URL_MICROVM",
    "http://%s:30088" % CUBE_PROXY_NODE_IP)

# Batch B WP3: only explicitly allowlisted BYO image repositories (the version
# still stores and executes an immutable sha256 digest).
IMAGE_TOKEN_KEY = os.environ.get("AGENTONE_IMAGE_TOKEN_KEY", "")
# Catalog-approved BYO images need a verified node pull path (registry CA
# trust + pull credential). Until that is enabled, only the static
# allowlist may be deployed.
IMAGE_CATALOG_DEPLOY = os.environ.get(
    "AGENTONE_IMAGE_CATALOG_DEPLOY", "").strip().lower() in ("1", "true", "yes")
# Node pull path for catalog images: registry host, the dockerconfigjson
# Secret referenced by runtime Pods (tenant puller), and the CA the nodes
# trust via containerd hosts.toml.
REGISTRY_HOST = os.environ.get("AGENTONE_REGISTRY_HOST", "172.16.3.14:30500")
REGISTRY_PULL_SECRET = os.environ.get("AGENTONE_REGISTRY_PULL_SECRET", "")
MCP_EXTERNAL_ENABLED = os.environ.get(
    "AGENTONE_MCP_EXTERNAL_ENABLED", "").strip().lower() in ("1", "true", "yes")
MCP_EGRESS_ALLOW = tuple(
    item.strip() for item in os.environ.get(
        "AGENTONE_MCP_EGRESS_ALLOW", "").split(",") if item.strip())
MCP_TIMEOUT_SECONDS = max(3, min(60, _int("AGENTONE_MCP_TIMEOUT_SECONDS", 15)))
APPROVAL_TIMEOUT_SECONDS = max(30, min(600, _int("AGENTONE_APPROVAL_TIMEOUT_SECONDS", 220)))
APPROVAL_TTL_SECONDS = max(60, min(3600, _int("AGENTONE_APPROVAL_TTL_SECONDS", 600)))
APPROVAL_WEBHOOK = os.environ.get("AGENTONE_APPROVAL_WEBHOOK", "")
AUTO_RESUME_SAFE_CHECKPOINTS = os.environ.get(
    "AGENTONE_AUTO_RESUME_SAFE_CHECKPOINTS", "").lower() in ("1", "true", "yes", "on")
AUTO_RESUME_MAX_AGE_SECONDS = _int("AGENTONE_AUTO_RESUME_MAX_AGE_SECONDS", 86400)
CONTAINER_POOL_TARGET = max(0, min(2, _int("AGENTONE_CONTAINER_POOL_TARGET", 0)))
CONTAINER_POOL_TTL = max(30, min(600, _int("AGENTONE_CONTAINER_POOL_TTL", 120)))
CONTAINER_POOL_TOKEN = os.environ.get("AGENTONE_CONTAINER_POOL_TOKEN", "")
# v72.1 Container pool autoscaler.  The static AGENTONE_CONTAINER_POOL_TARGET
# remains the manual mode switch; autoscale mode is opt-in and consumes the
# existing pool_targets decisions to scale labeled Runner Deployments.
CONTAINER_POOL_AUTOSCALE = os.environ.get(
    "AGENTONE_CONTAINER_POOL_AUTOSCALE", "").lower() in (
        "1", "true", "yes", "on")
CONTAINER_POOL_MAX = max(0, min(8, _int("AGENTONE_CONTAINER_POOL_MAX", 4)))
CONTAINER_POOL_MIN = max(0, min(
    CONTAINER_POOL_MAX, _int("AGENTONE_CONTAINER_POOL_MIN", 0)))
CONTAINER_POOL_SCALE_DOWN_DELAY_SECONDS = max(0, min(
    3600, _int("AGENTONE_CONTAINER_POOL_SCALE_DOWN_DELAY_SECONDS", 60)))
CONTAINER_POOL_TARGET_MAX_AGE_SECONDS = max(30, min(
    3600, _int("AGENTONE_CONTAINER_POOL_TARGET_MAX_AGE_SECONDS", 180)))
CONTAINER_POOL_AUTOSCALE_INTERVAL_SECONDS = max(1, min(
    60, _int("AGENTONE_CONTAINER_POOL_AUTOSCALE_INTERVAL_SECONDS", 5)))
CONTAINER_POOL_SIZER_INTERVAL_SECONDS = max(1, min(
    300, _int("AGENTONE_CONTAINER_POOL_SIZER_INTERVAL_SECONDS", 30)))
CONTAINER_POOL_NAMESPACE = os.environ.get(
    "AGENTONE_CONTAINER_POOL_NAMESPACE", "agentone-pool")
CONTAINER_POOL_PROFILES = tuple(
    item.strip() for item in os.environ.get(
        "AGENTONE_CONTAINER_POOL_PROFILES", "default").split(",")
    if item.strip()) or ("default",)
REGISTRY_TOKEN_KEY_FILE = os.environ.get("AGENTONE_REGISTRY_TOKEN_KEY_FILE", "")
REGISTRY_TOKEN_SERVICE = os.environ.get("AGENTONE_REGISTRY_TOKEN_SERVICE",
                                        "agentone-registry")
REGISTRY_TOKEN_ISSUER = os.environ.get("AGENTONE_REGISTRY_TOKEN_ISSUER",
                                       "agentone-registry")
REGISTRY_TOKEN_TTL = max(60, min(900, _int("AGENTONE_REGISTRY_TOKEN_TTL", 300)))
BYO_IMAGE_ALLOW = tuple(
    item.strip() for item in os.environ.get(
        "AGENTONE_BYO_IMAGE_ALLOW",
        "docker.io/agentone/byo-image-agent:wp3-v1").split(",") if item.strip())

# Batch B WP3: fixed, pre-imported code tool image.  Callers submit Python
# source only; the image, sandbox settings and resource limits are platform
# owned and not caller-selectable.
CODE_TOOL_IMAGE = os.environ.get(
    "AGENTONE_CODE_TOOL_IMAGE", "docker.io/agentone/code-tool:wp3-v1")
CODE_TOOL_TIMEOUT_SECONDS = _int("AGENTONE_CODE_TOOL_TIMEOUT_SECONDS", 60)
CODE_TOOL_MAX_BYTES = max(4096, _int("AGENTONE_CODE_TOOL_MAX_BYTES", 65536))
CODE_TOOL_MAX_FILE_BYTES = _int(
    "AGENTONE_CODE_TOOL_MAX_FILE_BYTES", 8 * 1024 * 1024)
# Short-lived runtime credential; 0 disables expiry (not recommended).
TOOL_TOKEN_TTL_SECONDS = _int("AGENTONE_TOOL_TOKEN_TTL_SECONDS", 6 * 3600)
CODE_TOOL_MAX_FILES = _int("AGENTONE_CODE_TOOL_MAX_FILES", 32)

# Batch B WP3: fixed Chromium image and a server-side target allowlist.  The
# image is pre-imported (imagePullPolicy=Never via the runtime adapter); only
# http/https on 80/443 with an allowlisted host is accepted.
BROWSER_TOOL_IMAGE = os.environ.get(
    "AGENTONE_BROWSER_TOOL_IMAGE", "docker.io/agentone/browser-tool:wp3-v2")
# Resident Browser Tool Runtime image (Playwright package + preinstalled
# Chromium bundle).  The one-shot image is kept for fallback.
BROWSER_RUNTIME_IMAGE = os.environ.get(
    "AGENTONE_BROWSER_RUNTIME_IMAGE", "docker.io/agentone/browser-tool:wp3-v3")
BROWSER_TOOL_TIMEOUT_SECONDS = _int("AGENTONE_BROWSER_TOOL_TIMEOUT_SECONDS", 45)
BROWSER_MAX_DOWNLOAD_BYTES = max(1024 * 1024, _int("AGENTONE_BROWSER_MAX_DOWNLOAD_BYTES", 16 * 1024 * 1024))
BROWSER_MAX_TEXT_BYTES = max(8000, _int("AGENTONE_BROWSER_MAX_TEXT_BYTES", 65536))
BROWSER_VIEWPORT = os.environ.get("AGENTONE_BROWSER_VIEWPORT", "640,480")
BROWSER_ALLOW = tuple(
    item.strip().lower() for item in os.environ.get(
        "AGENTONE_BROWSER_ALLOW", "pypi.org,github.com").split(",") if item.strip())
BROWSER_NO_PROXY = tuple(
    item.strip().lower() for item in os.environ.get(
        "AGENTONE_BROWSER_NO_PROXY",
        ".svc,.cluster.local,localhost,127.0.0.1").split(",") if item.strip())


# Preview experiment. Zero keeps all runtime creation on the cold path.
CUBE_WARM_POOL_TARGET = max(0, min(2, _int("AGENTONE_CUBE_WARM_POOL_TARGET", 0)))
CUBE_WARM_POOL_TTL = max(30, min(180, _int("AGENTONE_CUBE_WARM_POOL_TTL", 120)))
CUBE_POOL_TEMPLATE_FINGERPRINT = os.environ.get("AGENTONE_CUBE_POOL_TEMPLATE_FINGERPRINT", "")
# v72.2 Cube warm-pool autoscaler.  Static AGENTONE_CUBE_WARM_POOL_TARGET is
# unchanged and remains the manual mode switch.  Auto mode reads desired
# capacity from cube_pool_targets (written by the shared pool-sizer) and only
# operates pool specs explicitly configured for this controller.
CUBE_POOL_AUTOSCALE = os.environ.get(
    "AGENTONE_CUBE_POOL_AUTOSCALE", "").lower() in (
        "1", "true", "yes", "on")
CUBE_POOL_MAX = max(0, min(8, _int("AGENTONE_CUBE_POOL_MAX", 4)))
CUBE_POOL_MIN = max(0, min(
    CUBE_POOL_MAX, _int("AGENTONE_CUBE_POOL_MIN", 0)))
CUBE_POOL_SCALE_DOWN_DELAY_SECONDS = max(0, min(
    3600, _int("AGENTONE_CUBE_POOL_SCALE_DOWN_DELAY_SECONDS", 60)))
CUBE_POOL_TARGET_MAX_AGE_SECONDS = max(30, min(
    3600, _int("AGENTONE_CUBE_POOL_TARGET_MAX_AGE_SECONDS", 180)))
CUBE_POOL_AUTOSCALE_INTERVAL_SECONDS = max(1, min(
    60, _int("AGENTONE_CUBE_POOL_AUTOSCALE_INTERVAL_SECONDS", 2)))
CUBE_POOL_SIZER_INTERVAL_SECONDS = max(1, min(
    300, _int("AGENTONE_CUBE_POOL_SIZER_INTERVAL_SECONDS", 30)))
CUBE_POOL_CREATE_RECOVERY_SECONDS = max(0, min(
    300, _int("AGENTONE_CUBE_POOL_CREATE_RECOVERY_SECONDS", 15)))
CUBE_POOL_SPECS = os.environ.get("AGENTONE_CUBE_POOL_SPECS", "").strip()

# v55: service admission is opt-in. When disabled, the legacy create/enqueue
# path is unchanged. Tenant and tool-consumer limits are platform capacity
# guards, not per-service policy.
SERVICE_ADMISSION = os.environ.get(
    "AGENTONE_SERVICE_ADMISSION", "").lower() in ("1", "true", "yes", "on")
ADMISSION_TENANT_MAX_INFLIGHT = max(1, _int("AGENTONE_ADMISSION_TENANT_MAX_INFLIGHT", 64))
ADMISSION_POLL_SECONDS = max(1, min(30, _int("AGENTONE_ADMISSION_POLL_SECONDS", 2)))
TOOL_CONSUMER_ENABLED = os.environ.get(
    "AGENTONE_TOOL_CONSUMER", "true").lower() in ("1", "true", "yes", "on")

# v60 compatibility switches; capacity configuration does not drive a pool yet.
SANDBOX_TEMPLATES = os.environ.get('AGENTONE_SANDBOX_TEMPLATES', '').lower() in ('1','true','yes','on')
MCP_TOOL_PROJECTION = os.environ.get('AGENTONE_MCP_TOOL_PROJECTION', '').lower() in ('1','true','yes','on')

# v64d: estimated cost view. Unit prices are USD per 1M tokens; 0 disables the
# estimate (billing/账单 remains out of scope and is deliberately not billed).
MODEL_PRICE_INPUT_1M = _price("AGENTONE_MODEL_PRICE_INPUT_1M", 0.0)
MODEL_PRICE_OUTPUT_1M = _price("AGENTONE_MODEL_PRICE_OUTPUT_1M", 0.0)
