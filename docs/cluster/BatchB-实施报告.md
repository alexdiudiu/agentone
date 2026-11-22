# Batch B 实施报告：客户应用接入与 Agent 能力恢复

日期：2026-11-21
状态：**WP1、WP2 核心与 WP3 BYO Container/固定代码工具/固定 Browser 工具已实现、部署 v26，并完成 API、真实模型、真实浏览器与故障收敛验收；Batch B 在既定单租户边界内完成。当前部署为 v32（控制台产品化）。**
规格：`BatchB-技术规格.md`；基线：`codex/repository-baseline-20261121` / `5a96027`。

## 1. 已实现（WP1）

### 数据模型

- `customer_applications(id, owner_id, name, state, created_at)`
- `application_credentials(id, application_id, label, token_hash, state, expires_at, created_at)`
- `application_deployments(application_id, deployment_id, created_at)`
- `agent_sessions/turns/executions/usage_events/audit_events` 新增可空 `application_id,end_user_id`；旧数据为 NULL，保持 Batch A owner 路径。
- 应用凭据只绑定明确 Deployment；解绑/撤销后新请求 401。
- 应用级 Turn 限额 60/min；沿用 Session/Turn/File/字节配额。

### 应用调用鉴权

- 客户后端持应用凭据（服务端秘密），调用：
  - `Authorization: Bearer <app credential>`
  - `X-AgentOne-End-User`
  - `X-AgentOne-Timestamp`
  - `X-AgentOne-Signature = HMAC-SHA256(app credential, app_id:end_user:timestamp)`
- 时间窗 ±300 秒；缺失/伪造签名/未绑定 Deployment 均 401。
- 应用凭据无法访问 `/api/*` 管理 API（用户/工作负载 principal 都不匹配）。
- 旧 deployment token 仍可用，但只代表 owner 级调用，不能访问应用 Session。
- 审计记录 application/end_user/session/execution/revision。

### Session / Workspace 隔离

- Session 创建/读取同时校验 `deployment_id + application_id + end_user_id`。
- 不同最终用户、不同应用相同 user_id 相互 404。
- Workspace 前缀：
  - 应用：`apps/<app>/users/<end_user>/agents/<agent>/sessions/<session>/`
  - 旧 Batch A：`agents/<agent>/sessions/<session>/`
- Endpoint 增加文件列表/上传/下载；guest 上下文、版本下载、文件删除均按作用域读取。

### 参考客户端

`examples/batch_b_customer_app/`：

- `provision.py`：创建应用、签发凭据、绑定 deployment；凭据写入 0600 env，不打印。
- `server.py`：浏览器 → 客户示例后端 → AgentOne Endpoint；Alice/Bob 演示登录；应用凭据与 end-user HMAC 只在后端。
- 支持新建会话、上传、多轮、轮询、文件列表、report 下载。
- 明确演示登录不是生产账户系统。

## 2. 验收

### PostgreSQL（独立 `agentone_test`）

- Batch B 5/5：凭据绑定/解绑、撤销、跨用户/跨应用 Session、Workspace 前缀、owner 隔离。
- Batch A 回归 6/6：owner/版本固定/串行 Turn/Workspace/Endpoint/Execution 幂等。

### API / Endpoint（真实部署）

`tests/batch_b_accept.py` 全部通过：

- 应用创建/凭据/绑定；应用凭据不能调管理 API。
- 缺签名/坏签名/未绑定 Deployment 401。
- app A alice、app A bob、app B alice 三个 Session；跨用户/跨应用同 user_id 404。
- 文件上传只对 app A alice 可见；app B alice 无文件、无 Session 数据。
- 真实模型 Turn SUCCEEDED；report.md 可下载。
- 撤销 app B 凭据后立即 401。

### 参考客户端

`reference-client.txt`：Alice 新建 Session、上传 CSV、真实 Turn SUCCEEDED、report 下载；Bob 新建 Session 后 files/turns 为空，`isolation_ok=true`。

### 证据

`evidence/batch-b/2026-11-21/wp1-acceptance-v16.json`、`reference-client-v16.txt`、`wp2-acceptance.json`、`capability-console.png`；WP3：`wp3-byo-image.json`、`wp3-code-tool.json`、`wp3-browser-tool.json`、`wp3-code-model.json`、`wp3-browser-model.json`、`worker-recovery-v26.json`、`code-tool-recovery.json`、`revocation-cancel.json`、`batch-b-browser-acceptance.json`、`preflight-v26.json`、`acceptance-v26.json`、`wp1-regression-v26.json`、`wp2-regression-v26.json`；`evidence/batch-a/2026-11-21/worker-recovery.json`、`nodeport-11-defect.txt`；`docs/cluster/网络遗留核对-2026-11-21.md`。

## 2A. WP2 核心能力（Memory/Skills/Knowledge/固定 MCP）

- **Memory**：`memory_items` PostgreSQL；session 与 long_term 两种显式作用域；按键 CAS `expected_revision`、来源 JSON、软删除墓碑、32 key/32KB 配额；应用/最终用户/Agent 作用域。
- **Skills**：`skills` + 不可变 `skill_versions`；revision CAS；发布快照、SHA、最多 32 版本；绑定到 Agent Version；只注入指令文本，不授予工具/网络。
- **Knowledge**：`knowledge_documents` + `knowledge_versions`；lexical-v1 检索（非向量）；段落/版本/出处 checksum；应用共享与 end-user 私有可见性过滤；删除墓碑。
- **固定 MCP**：`agentone/mcp_server.py` 是真实 stdio JSON-RPC MCP 服务（initialize/tools/list/tools/call），只有 `runtime_info`/`workspace_rules` 两个只读工具；平台客户端固定脚本/环境/超时 4s，校验目录和只读注解；`mcp_calls` 记录 PENDING/SUCCEEDED/FAILED，每 Turn 最多 8 次，审计。
- **版本绑定**：`agent_drafts/agent_versions.capabilities` 冻结 memory/skill IDs/knowledge IDs/MCP tools；发布后旧会话按冻结版本执行。
- **运行路径**：runtime context 注入能力；配置式 Standard Loop 自动附加 Skill 文本并提供 `knowledge_search`/`mcp_call`/Memory 工具；BYO `call()` 支持 `memory.*`/`knowledge.search`/`mcp.call`。
- **控制台**：新增“能力”页（创建/发布 Skill、创建/删除 Knowledge、显示固定 MCP 目录）和 Agent 编辑器的能力绑定表单。

验收：
- PostgreSQL `agentone_test`：Batch B WP1 5 项 + WP2 4 项全部通过（Memory CAS/隔离、Skills 版本、Knowledge 可见性/出处、真实 MCP 子进程）。
- API/BYO 能力闭环：`wp2-acceptance.json` 全部通过（Skill 注入、Memory session CAS、long-term、Knowledge 搜索出处、真实 MCP、Execution 版本）。
- 控制台：`capability-console.png`（Agent 能力绑定）与 `apps-console.png`。

## 2B. WP3 BYO 镜像与工具运行环境

部署：`agentone/phase1:batch-a-v26`，四节点本地镜像校验 4/4，api/worker/reconciler 均 v26、0 重启；ConfigMap 增加 BYO allowlist、代码工具与 Browser 工具参数。

### BYO Container 镜像

- 契约：镜像监听 `:8080`，`GET /healthz` 就绪，`POST /v1/turns` 接收 `{turn_id,session_id,version_id}`；镜像内 Loop 用短期工作负载令牌调用 `/api/runtime/context|model|complete`。平台不替换 command、不注入 provider key/DB DSN/宿主凭据。
- 平台：`imagePullPolicy=Never`，只接受 allowlist 仓库；Agent Version 保存 `image_ref` + `sha256` config digest，Pod Ready 后校验 `container_statuses[0].image_id` 包含该 digest；不匹配即删除 Pod 并失败。
- 为什么不是 `repo@sha256:...` 引用：现场 kubelet 对带 `@sha256` 的本地导入镜像拉取超时；改为固定 tag + `Never` + imageID digest 校验，等价保证不可变且可诊断。
- 一轮一 Pod；执行状态、Artifact、Execution 版本、release、Pod 清理均验证。
- 取消：用户取消后平台把 Turn/Job 置 CANCELLED，worker 监视产品状态并向镜像 `POST /v1/turns/<id>/cancel`；镜像在模型调用前后检查取消标志，不再提交 completion；Pod 由 release 循环删除。
- Cube/VM 明确不支持该 BYO 契约（镜像/探针/文件语义未迁移），草稿在服务端拒绝非 Container。

示例镜像：`docker.io/agentone/byo-image-agent:wp3-v2`（config digest `sha256:d448ae9e7d70a37148155e4b4ba7088e03a9350bb338a1e04e3145f8cc163454`），源码 `examples/byo_image_agent/`。

验收 `tests/batch_d_accept.py` 13/13：allowlist/非法 digest/Cube 拒绝、版本不可变、真实 Turn、report Artifact、Execution 版本、release/Pod 清理、运行中取消、取消后状态与清理。证据 `wp3-byo-image.json`。

### 固定代码工具（Container）

- 镜像：`docker.io/agentone/code-tool:wp3-v1`（config digest `sha256:011250a760f4225ec0460503fcd3d370b638ce035c104f7b6b9621b5467cc1d2`），只提供固定 Python 3.12；调用方只提交源码，不能选镜像。
- 沙箱：uid/gid 65534、`runAsNonRoot`、`allowPrivilegeEscalation=false`、`drop ALL`、`seccomp=RuntimeDefault`、根文件系统只读、仅 `/tmp` emptyDir、不自动挂载 ServiceAccount、不注入平台数据凭据、沿用 agent NetworkPolicy/egress proxy。
- 入口：`POST /api/tools/code`（owner）与 `POST /api/runtime/tools/code`（工作负载令牌需 `tools` 资源）；返回 job id，`GET /api/tasks/<id>` 或 `GET /api/runtime/tools/code/<id>` 查询。超时 60 秒，源码上限 20KB。
- 取消/回收：复用 ledger 取消与 release，删除 Pod；不做任意依赖安装。
- 验收 `tests/batch_d_code_tool.py` 8/8：空源码拒绝、固定镜像、真实运行输出、沙箱字段、正常清理、运行中取消、取消后状态与 Pod 清理。证据 `wp3-code-tool.json`。
- 真实模型闭环 `tests/batch_d_code_model.py` 7/7：能力绑定冻结、真实模型 Turn、模型实际调用 `code_run` 与 `write_file`、report.md 产物、Execution 版本、对应 `code_tool` Job SUCCEEDED/exit 0/released。证据 `wp3-code-model.json`。

### 固定 Browser 工具（Container）

- 镜像：`docker.io/agentone/browser-tool:wp3-v2`（config digest `sha256:d528c4c557dc059932672dea21e21e5ebf8f892c3aabf464f33983afdd2e94ed`），基于固定 Playwright Python 镜像（`mcr.microsoft.com/playwright/python:v1.48.0-jammy@sha256:6bbd515848db4042068571135979b6ee6d330a794b28e037e3a6ccd7f2abfa26`，Chromium **130.0.6723.31**）；runner 直接驱动固定 Chromium headless CLI，不安装/不拉取任意浏览器。
- 目标：仅 `http/https`、80/443、主机在 `AGENTONE_BROWSER_ALLOW`（当前 `pypi.org,github.com,agentone-api.agentone-system.svc.cluster.local`）；平台 API 与 runner 双重校验；未授权目标 400，不创建 Pod。
- 动作：`inspect`（标题/有界文本）、`screenshot`（PNG）、`pdf`；外部经统一 Squid，集群内 `.svc` 直连。真实外部操作已验证 `https://pypi.org/`（标题/文本/字节数）；内部受控页用于取消。
- 下载：仅写 `/tmp/downloads`（每轮清空），返回文件名/字节/SHA256，≤30KB 时返回受限 base64；Pod 删除后不保留目录。
- 超时 45 秒；超时 kill 整个进程组；取消删除 Pod。
- 沙箱：uid/gid 65534、非 root、只读根盘、`/tmp` 与 `/dev/shm` emptyDir、`drop ALL`、`RuntimeDefault` seccomp、无 ServiceAccount token。
- 验收 `tests/batch_d_browser_tool.py` 14/14：未授权/non-http/非法 action 拒绝、固定镜像、沙箱、内部真实导航、外部 pypi 真实导航、截图下载目录、清理、运行中取消与清理。证据 `wp3-browser-tool.json`。
- 真实模型闭环 `tests/batch_d_browser_model.py` 7/7：真实模型实际调用 `browser_open`、返回页面标题、写 report.md、Browser Job SUCCEEDED/released。证据 `wp3-browser-model.json`。

### 真实浏览器与参考客户端

`tests/batch_b_browser_accept.js`（Playwright Chromium，桌面 1280×900、移动 390×844）13 步全部通过：

- 控制台创建 BYO Memory Agent，绑定 Skill + 长期 Memory，发布 v1、部署、新建会话；再发布 v2，Deployment 仍固定 v1，旧会话 Turn 的 Execution 仍为 v1。
- 控制台创建两个客户应用，分别绑定同一 Deployment、签发两份服务端凭据。
- 两个参考后端（8081/8082）→ 浏览器：App A Alice 上传文件/写 Memory；Bob 看不到文件且 Memory 只读自己的；App B Alice 看不到 App A 文件且长期 Memory 初始为空；再回 App A，Alice 读到自己的值、不受 App B 影响。
- 参考客户端所有 Turn 的 Execution 均为 v1；移动端无横向溢出。
- 证据：`batch-b-browser-acceptance.json`、`batch-b-console-desktop.png`、`batch-b-console-mobile.png`、`batch-b-reference-alice-desktop.png`、`batch-b-reference-mobile.png`。

### 取消、Worker 故障与撤销收敛

- `worker-recovery-v26.json`：慢 BYO Turn 运行中删除全部 worker；Job/Turn/Execution FAILED、runtime RELEASED、Pod 删除；无未提交 Artifact、文件集不变、Turn 用量只 +1、无模型调用。
- `code-tool-recovery.json`：代码工具运行中删除全部 worker；Job FAILED、RELEASED、Pod 删除。
- `revocation-cancel.json`：应用 Turn 运行中撤销应用凭据；新 Endpoint Session 401；取消后 Turn/Job/Execution CANCELLED、RELEASED、Pod 删除、无未提交 Artifact、文件集不变、Turn 用量只 +1、无模型调用。
- 最终审计：`agentone-runtime` 无 managed Pod；ledger 无 QUEUED/RUNNING/RECOVERING，也无 PENDING/FAILED release。

### 回归

- v26 三运行时预检 container/cube/vm 全部通过：`preflight-v26.json`；完整 Batch A 主流程 `batch_a_accept.py` 15 步全部通过（含 container/cube/vm 真实 Turn、BYO、版本固定、配额、取消、Endpoint）：`acceptance-v26.json`。
- v26 WP1 `batch_b_accept.py` 全部通过：`wp1-regression-v26.json`。
- v26 WP2 `batch_c_accept.py` 全部通过：`wp2-regression-v26.json`。
- PostgreSQL `agentone_test` 9/9 通过。
- 说明：Batch A 完整套件已在 v26 重跑并通过；WP1/WP2 另有专项回归。

## 3. 未完成 / 边界

- **BYO 仅 Container**：Cube/VM 未实现 entrypoint/health/IO/取消契约；不宣称任意镜像可在三后端运行。
- **Browser 仅固定 allowlist 与固定动作**：不是通用公网浏览器；不开放任意 URL、任意 flag、任意依赖安装。下载目录随 Pod 删除，不持久化为 Workspace Artifact。
- **WP2 仍是核心竖切**：Memory 无独立浏览/编辑页；Knowledge 无批量导入/预览页；Skills 无编辑/撤销 UI（API 已有）；固定 MCP 仅一个内置只读服务，无通用注册市场。
- 控制台最小“应用”页；更完整的应用/凭据/审计管理仍待补。
- 应用级客户端全局限流为 60 turn/min；更细的请求/凭据限额待后续。
- 应用凭据与 end-user 签名共用同一个服务端密钥；生产仍要求客户后端保管，不能下发浏览器。
- 单租户、单实例 PostgreSQL、无 SSO/RBAC/计费/HA 不变；Batch B 完成不代表公开 B2C 或准商用承诺。
