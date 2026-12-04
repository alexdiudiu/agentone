# v57 Tool Runtime 协议

日期：2026-12-03。状态：v57.1/v57.2 已实现，预览候选 86（复审修复 + 父任务 fence）验证；Ledger job 化列入 v58。

## 目标

把当前“Code 常驻 Pod / Browser 一次性 Job”收敛为统一的 Tool Runtime 协议，使 v58 Tool Gateway、文件交换和 v59 Workspace 有稳定承载接口。

## 1. 会话生命周期

### 创建

`POST /v1/tool-sessions`

```json
{
  "agent_session_id": "uuid",
  "tool_version_id": "uuid",
  "runtime_profile": "code|browser|workspace",
  "ttl_seconds": 3600,
  "lease": {"owner": "api|worker", "fence": 7}
}
```

响应：

```json
{
  "tool_session_id": "uuid",
  "state": "STARTING|READY|FAILED",
  "runtime_ref": "pod/name",
  "address": "10.244.x.x:8099",
  "protocol_version": "v1",
  "capabilities": ["execute", "files", "browser", "cancel"]
}
```

要求：

- 创建幂等键：`agent_session_id + tool_version_id`；
- 只有平台控制面可创建；
- 返回 lease/fence，旧 fence 不能执行；
- `STARTING` 不算容量已就绪；
- 创建失败不得留下半成品 Session。

### 查询/健康

- `GET /v1/tool-sessions/{id}`：状态、lease、TTL、runtime_ref、计数。
- `GET /v1/tool-sessions/{id}/health`：`READY|BUSY|DEGRADED|FAILED`。

### 关闭/回收

- `DELETE /v1/tool-sessions/{id}`：幂等；先停止执行，再释放资源。
- `POST /v1/tool-sessions/{id}/cancel`：取消当前 invocation，Session 保留。
- 关闭/过期后的状态：`CLOSED|EXPIRED`，不再接受 execute。

## 2. 执行协议

`POST /v1/tool-sessions/{id}/execute`

```json
{
  "invocation_key": "stable-parent-step-ordinal",
  "operation": "code|browser|shell|custom",
  "input": {...},
  "timeout_seconds": 60,
  "files": {
    "inputs": [{"path": "data.csv", "size": 123, "sha256": "..."}],
    "outputs": true
  }
}
```

响应：

```json
{
  "state": "SUCCEEDED|FAILED|CANCELLED|UNKNOWN",
  "exit_code": 0,
  "stdout": "...",
  "stderr": "...",
  "files": {
    "outputs": [{"path": "chart.png", "size": 456, "sha256": "...", "mime": "image/png"}]
  },
  "invocation_id": "uuid",
  "error": null
}
```

规则：

- `invocation_key` 稳定；重复请求返回已有结果，不重复执行；
- 同一 Session 默认串行；并发模式需显式声明；
- 超时/崩溃必须返回 `UNKNOWN` 或可对账状态，不能伪装成安全失败；
- `UNKNOWN` 不自动重试；
- 取消与执行开始必须有明确顺序；
- 执行预算、输出大小、文件数量由 Tool Version/平台限制。

## 3. 文件协议

### 上传输入

`PUT /v1/tool-sessions/{id}/files/{path}`

- `Content-Type`、`X-Content-SHA256`、`Content-Length`；
- 路径规范化，拒绝绝对路径、`..`、NUL、符号链接逃逸；
- 单文件/总大小/数量上限；
- 冲突策略：`reject|replace`，默认 reject。

### 列举/下载

- `GET /v1/tool-sessions/{id}/files?prefix=...`
- `GET /v1/tool-sessions/{id}/files/{path}`

返回 Manifest：path、size、sha256、mime、created_at。

### 产物回写

执行结束后，平台按输出 Manifest：

1. 校验路径/大小/SHA256；
2. 写入 Agent Session 工作区与对象存储；
3. 失败时标记 invocation `PARTIAL`，保留可重试产物；
4. 不把未校验的文件写入业务工作区。

### 文件交换边界

- 工具沙箱只看到显式输入文件；
- 输出只收集显式声明的 `outputs`；
- 不允许读取 Agent Memory、业务凭证、其他 Session 文件；
- 大小/类型/路径/病毒扫描策略由平台定义。

## 4. Browser 协议

Browser 使用同一 Session 协议，增加：

- `POST /v1/tool-sessions/{id}/browser/action`
  - `open|click|type|scroll|screenshot|pdf|download|upload`
- `GET /v1/tool-sessions/{id}/browser/screenshot`
- `GET /v1/tool-sessions/{id}/browser/download/{name}`
- `PUT /v1/tool-sessions/{id}/browser/upload/{name}`
- `WS /v1/tool-sessions/{id}/cdp`（可选，仅平台内部）

要求：

- 持久 Chromium 进程；
- 页面/Cookie/LocalStorage/标签页跨调用保留；
- 下载进入文件工作区；
- 上传从文件工作区读取；
- 网络 allowlist、代理、TLS 校验、下载大小限制；
- 不暴露业务凭证；
- 空闲 TTL、崩溃重建、取消与回收。

## 5. 状态机

```text
CREATED -> STARTING -> READY -> BUSY -> READY
                          |       |
                          v       v
                        FAILED  CLOSED/EXPIRED
```

- 只有 `READY` 可执行；
- `BUSY` 可取消；
- `FAILED` 保留错误证据，进入回收；
- `CLOSED/EXPIRED` 不可恢复，只能新建 Session。

## 6. 安全与账本

- Tool Runtime 不持有平台数据凭证；
- 平台用短期 Tool Session Token 调用，Token 绑定 tenant/session/fence；
- 创建/回收纳入 Ledger job 或等价 lease/fencing；
- Reconciler 负责孤儿 Pod、CLOSED/EXPIRED、失去 heartbeat 的 Session；
- UNKNOWN 副作用保留，不自动重试；
- 所有执行/文件/审批写审计，不记录原始业务内容到公共指标。

## 7. 错误码

- `TOOL_SESSION_NOT_FOUND`
- `TOOL_SESSION_NOT_READY`
- `TOOL_SESSION_CLOSED`
- `TOOL_LEASE_STALE`
- `TOOL_INVOCATION_CONFLICT`
- `TOOL_TIMEOUT`
- `TOOL_CANCELLED`
- `TOOL_FILE_TOO_LARGE`
- `TOOL_FILE_PATH_INVALID`
- `TOOL_UNKNOWN_OUTCOME`

## 8. 验收矩阵

1. 同一 Session 两次 code 执行保留变量与 /tmp 文件；
2. Browser 两次操作保留页面/Cookie；
3. 文件输入/输出 Manifest、hash、大小、路径校验；
4. 重复 invocation_key 不重复执行；
5. 取消与执行竞争、超时、崩溃、UNKNOWN；
6. API/Worker/Runtime 重启恢复；
7. 旧 fence 不能执行；
8. 多 Session 隔离、并发上限；
9. 文件写回失败补偿；
10. 真实标准/BYO/工具/审批链路。

## 9. 实施拆分

- v57.1：Code 文件协议（输入 Manifest、`/files`、产物回写、校验）。
- v57.2：Browser 持久 Session/CDP、下载/上传。
- v57.3：Ledger lease/fencing、Reconciler、API 崩溃恢复。
- v58：Tool Gateway 统一路由、审批、调用预算、文件交换 UI/API。
- v59：Workspace Mode 共享文件系统、挂起/恢复/快照。

## 10. 实现状态与代码映射（v57.1/v57.2，候选 86）

### 已实现

- `agentone/tool_runtime.py`
  - 常驻 Tool Server：`GET /health`、`POST /execute`、`POST /cancel`、
    `GET/PUT /files`；
  - 除 `/health` 外全部校验 `Authorization: Bearer <token>`；Token 在 Pod
    创建时生成并注入 `AGENTONE_TOOL_TOKEN`；
  - 复用已存在 Pod 时从 Pod spec 采纳原 Token，避免“新 Token + 旧 Pod”
    导致后续执行全部 401；
  - `invocation_key` 去重：已完成结果缓存返回；并发重复请求在串行锁内返回
    缓存结果（服务端仍有 `TOOL_INVOCATION_CONFLICT` 保护）；
  - 工作目录 `/tmp/agentone-workspace`，路径拒绝绝对路径、`..`、NUL、
    反斜杠与 realpath 逃逸；
  - 文件大小/数量上限（默认 8 MiB/128 个；平台侧 32 个输入）；
  - 输出 Manifest（path/size/sha256/mime/mtime）；输出收集失败时执行状态降级
    为 `PARTIAL`；
  - POST/PUT 对新建 Pod 的瞬时跨节点连接拒绝做 3 次短重试；执行按
    `invocation_key` 幂等，上传覆盖写，重试安全；
  - `reconcile`：清理 CLOSED/EXPIRED/CLOSING 的运行 Pod；运行中 Session
    丢失 Pod 时清空地址；CLOSING 且 Pod 已消失时落 CLOSED。
- `agentone/api.py`
  - `/api/runtime/tools/code/execute`：workload 凭据 + `tools` 资源 +
    Code 工具绑定 + 审批；创建/复用 Tool Session；输入文件先上传；DB 级
    invocation 幂等；结果与 Manifest 落库；异常记 `UNKNOWN`；
  - `GET/PUT /api/tool-sessions/{id}/files`（平台代理传输，不向调用方暴露
    Runtime Token）；路径在 API 与 Runtime 双层校验；
  - `POST /api/tool-sessions/{id}/cancel`；
  - `POST /api/tool-sessions/{id}/invocations/{iid}/resolve`（管理员，仅
    `UNKNOWN/PARTIAL`）；
  - `POST /api/tool-sessions/{id}/close` 与 Agent Session 关闭：先
    `CLOSING`，停 Pod 后 `CLOSED`；停失败保留 `CLOSING` 交 Reconciler。
- `agentone/capabilities.py`
  - `tool_sessions`：`lease_owner/lease_fence/lease_until`、
    `runtime_address/runtime_token`；每次使用按 Tool Version 的
    `idle_ttl_seconds` 续期 `idle_expires_at`；
  - `tool_invocations`：`invocation_key`（唯一索引）、`managed_by`
    （api/job）、`input_manifest/output_manifest/result`；状态含 `PARTIAL`；
  - `get_or_create_tool_session` 返回 `runtime_address/runtime_token/
    lease_fence`；创建由 advisory lock + `tool_sessions_active` 唯一索引
    保证幂等。
- `agentone/product.py::finish_tool_invocations_for_job` 只收敛
  `managed_by='job'` 的一次性工具调用，不能覆盖 API 常驻执行的结果。
- `deploy/phase3/tool-runtime-network-policy.yaml` 已应用到
  `agentone-runtime`：仅允许 `agentone-system` 访问 8099；出站允许 DNS、
  集群 Service/Pod 的 80/443/8080（NetworkPolicy 在 DNAT 后按 targetPort
  评估）与 3128 出口代理；验证直连 1.1.1.1:443 超时、集群内 DNS 与
  Service 正常。
- `agentone/guest_bootstrap.py::run_code` 优先走常驻 Session；一次性
  `/api/runtime/tools/code` 仅作兼容回退；`run_browser` 同理优先
  `/api/runtime/tools/browser/execute`，404/405 时回退一次性 Job。
- `agentone/browser_runtime.py`：Playwright 持久 Chromium；Playwright 同步
  API 固定在一个工作线程执行；动作与文件 Manifest 见上；镜像
  `browser-tool:wp3-v3` 由 wp3-v2 + Playwright 1.48.0 构建。
- `agentone/tool_runtime.py::_start_with_server`：Code/Browser 共用的 Pod
  启动器（镜像、env、资源、/dev/shm、Token 采纳、健康等待）。
- 测试：`tests/test_tool_runtime.py` 在本地子进程运行两个内嵌服务，覆盖
  鉴权、去重、文件/Manifest、路径、取消；加入 local 组。

### Browser 持久运行时（v57.2）

- `agentone/browser_runtime.py`：常驻 Chromium（Playwright 1.48 + 镜像内
  chromium-1140），`--user-data-dir=/tmp/agentone-browser-profile`，
  Cookie/LocalStorage/页面跨调用保留；
- 动作：`open|click|type|press|scroll|back|forward|reload|screenshot|pdf|
  content|download|upload`；截图/PDF/下载写入会话工作区并返回 Manifest；
- 目标主机在 API（初始 URL）与 Runtime（`context.route` 请求级）双层按
  `BROWSER_ALLOW` 校验；重定向、点击导航、子资源与 `eval` 发起的请求统一
  拦截，返回 `blocked_requests` 计数；出站经 `BROWSER_PROXY`，
  `BROWSER_NO_PROXY` 内的集群地址直连；
- `POST /api/runtime/tools/browser/execute` 与 Code 相同：workload 凭据、
  `tools` 资源、Browser 绑定、审批、Tool Session、invocation 幂等；
- 镜像 `docker.io/agentone/browser-tool:wp3-v3`（由 wp3-v2 + Playwright
  构建），Pod 仍以 65534、只读根文件系统、`/tmp` 与 `/dev/shm` emptyDir
  运行；NetworkPolicy 同一选择器覆盖。
- 一次性 `browser_tool` Job 保留为兼容回退；`guest_bootstrap.run_browser`
  优先走常驻路由。

### 明确未实现（v58）

- Browser CDP 不对外暴露；`download` 仅支持选择器或 URL 触发，复杂下载
  策略、上传大小配额、网络 allowlist 的按 Tool Version 配置留 v58。
- 会话工作区仍未回写用户 CephFS；v59 Workspace。
- Tool Session 创建/回收仍由 API + PostgreSQL 会话注册表 + Reconciler
  负责，不是 Ledger job。理由：Tool Session 是长生命周期资源而非一次性任务；
  幂等、lease/fence、孤儿回收已由注册表唯一索引、advisory lock、
  `lease_fence` 与 Reconciler 提供。接入 Ledger job 留到 v58 统一 Gateway。
- 文件仍是“会话工作区 + 平台代理下载”，未回写用户 CephFS 工作区；v59
  Workspace Mode 统一。
- `lease_fence` 已持久化并在每次绑定 Runtime 时递增，但 Runtime 侧实际
  以短期 Token 鉴权；fence 号用于后续多 Runtime 切换，不在本版执行路径
  做数值比较。
- 同一 Session 串行执行；显式并发模式未开放。
- 运行中取消未支持：`/cancel` 只对尚未开始的 invocation 生效。
- 文件上限：单文件 PUT/GET 8 MiB、Browser 下载 5 MiB、工作区总量
  64 MiB/128 文件；超出返回 413（`TOOL_WORKSPACE_QUOTA`）。
- Runtime 并发幂等在锁内二次检查结果缓存；上传用 `mkstemp` 随机临时文件，
  不跟随调用方预置的 `.part` 符号链接。
- 短期 Token 默认 6 小时（`AGENTONE_TOOL_TOKEN_TTL_SECONDS`），过期返回
  401 `TOKEN_EXPIRED`；API 重建 Runtime 并换新 Token/fence 后重试一次。
- `lease_fence` 通过 `X-AgentOne-Fence` 头校验，旧 fence 返回 409
  `TOOL_LEASE_STALE`。
- API 在 STARTED 后崩溃的 resident invocation 由维护线程在 10 分钟后回收
  为 `UNKNOWN`（`runtime recovery: API interrupted`）；管理员可对
  `STARTED/UNKNOWN/PARTIAL` 做人工终态。
- 审批等待结束后重新校验 job/turn/session 仍有效，否则 409，不再继续执行。
- workload token 绑定父 job `fence`；`_job_context` 缺失或不匹配即 409
  `job fence has changed`，Code/Browser 常驻入口同样受此约束。

### 对 Codex 评审问题的决策

1. **创建是否必须走 Ledger**：本版不改成 Ledger job，采用“PostgreSQL
   注册表 + 唯一索引 + advisory lock + lease_fence + Reconciler”等价机制；
   v58 Gateway 统一时再评估迁移。
2. **文件传输**：平台代理传输（API ⇄ Runtime HTTP），调用方不接触对象存储
   或 Runtime Token；CephFS 回写留到 v59。
3. **Browser CDP**：只做内部协议；v58 先补镜像与持久进程，再开放动作集。
4. **串行是否足够**：本版足够；并发模式与每 Session 配额在 v58 一起定义。
5. **UNKNOWN 与 PARTIAL**：`UNKNOWN` = 执行结果未知（副作用可能发生，不自动
   重试，需人工 resolve）；`PARTIAL` = 执行成功但产物收集/回写不完整。两者
   都保留现场，不伪装成安全失败。
6. **v58 Gateway**：协议 v57.1 已冻结路由、鉴权、幂等、文件 Manifest 与状态
   机；Gateway 可在其上做统一路由与预算。
