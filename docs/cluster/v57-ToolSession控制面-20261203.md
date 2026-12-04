# v57 Tool Session 实施记录（2026-12-03）

## 状态

- 已实现：Tool Session 注册与复用、Tool Invocation 记录、工具版本绑定、Session API、会话页“工具会话”、Worker 完成对账。
- **已实现（Code，v57.1）**：常驻 Code Runtime（Token 鉴权、invocation 去重、工作区、文件上传/下载/Manifest、取消、租约 fence、CLOSING 生命周期、Reconciler 孤儿回收）；API 代理文件读写；`UNKNOWN/PARTIAL` 与人工 resolve；Tool Runtime NetworkPolicy。
- **已实现（Browser，v57.2）**：持久 Chromium Tool Session（Playwright 1.48 + wp3-v3 镜像）；导航/点击/输入/滚动/返回/截图/PDF/下载/上传/取文/eval；Cookie、LocalStorage、标签页跨调用保留；初始 URL + 请求级 allowlist 校验（重定向/子资源/eval 请求统一拦截，`blocked_requests` 可观测）；出站经 Squid，集群内地址直连；截图/PDF/下载产出 Manifest；API `POST /api/runtime/tools/browser/execute` 与 Code 同审批/账本；一次性 browser Job 保留回退。
- 已部署：预览候选 86（`sha256:a79576fa…`）；Codex 复审 5 项 P1 与父任务 fence 校验已修复，待复审。
- 生产仍为 v56 候选 63；v57 仅预览，未做生产回退演练。
- **未完成**：Ledger job 化、用户 CephFS 回写、显式并发模式、Browser CDP 对外，列入 v58/v59；理由与边界见 [Tool Runtime 协议](v57-ToolRuntime协议-20261203.md)。

## 数据契约

- `tool_sessions`：
  - `agent_session_id`、`tool_version_id`、`tool_kind`
  - `state`（ACTIVE/IDLE/CLOSING/CLOSED/EXPIRED）
  - `runtime_ref`、`runtime_address`、`runtime_token`、`workspace_key`
  - `lease_owner`、`lease_fence`、`lease_until`、`idle_expires_at`
  - `invocation_count`、`created_at`、`last_used_at`
  - 同一 Agent Session + Tool Version 只能有一个 ACTIVE/IDLE 记录；
    CLOSING 不占用唯一索引，关闭中的旧 Session 可与新 Session 并存。
- `tool_invocations`：
  - `tool_session_id`、`turn_id`、`job_id`、`tool_version_id`
  - `invocation_key`（同 Session 唯一，用于跨 API 重启幂等）
  - `managed_by`（api/job；Worker 只收敛 job 侧一次性调用）
  - `args_sha256`、`state`（STARTED/SUCCEEDED/FAILED/CANCELLED/UNKNOWN/PARTIAL）
  - `input_manifest`、`output_manifest`、`result`
  - `result_key`、`error`、`created_at`、`finished_at`
- 内置 Code/Browser 在 Agent 版本中固定为 `builtin-code-v1` / `builtin-browser-v1`。

## API/UI

- `GET /api/tool-sessions?agent_session_id=...`
- `GET /api/tool-sessions/{id}/invocations`（含 invocation_key 与输入/输出 Manifest）
- `GET /api/tool-sessions/{id}/files?prefix=`：Manifest 列表
- `GET /api/tool-sessions/{id}/files?path=…`：下载（平台代理，不暴露 Runtime Token）
- `PUT /api/tool-sessions/{id}/files?path=…`：上传（≤8 MiB，路径双层校验）
- `POST /api/tool-sessions/{id}/cancel`：取消尚未开始的 invocation
- `POST /api/tool-sessions/{id}/invocations/{iid}/resolve`：管理员对
  `UNKNOWN/PARTIAL` 做人工终态（SUCCEEDED/FAILED/CANCELLED）
- `POST /api/tool-sessions/{id}/close`：`CLOSING` → 停 Runtime → `CLOSED`
- Code/Browser 工具 enqueue 时：
  - 解析 Agent 版本绑定的工具版本；
  - 获取/创建 Tool Session；
  - 将 `tool_session_id`、`tool_version_id` 写入 Job payload；
  - 创建 STARTED invocation；
  - Job 成功/失败由 Worker 更新 invocation 终态。
- 会话详情新增“工具会话”卡片：版本、类型、状态、调用次数、最近使用、调用记录、关闭。
- Tool Session 关闭后不可重复关闭；过期记录可标记 EXPIRED。

## 验证

- 本地标准组：250 passed、114 skipped、13 subtests passed
  （离线 venv：pytest、pg8000、kubernetes、pypdf 按部署固定版本）。
- PostgreSQL 组：每个 suite 使用独立新建 `*_test` 库，15/15 组通过：
  task_ledger 25、phase1_recovery 19、cluster_resource_lifecycle 12、
  vpc_lifecycle 4、batch_a_product 18、batch_c_capabilities 14、
  v42_concurrency 35、memory_retrieval 49、images、registry_token 6、
  container_pool 5、tenant_members 1、review_pg、admission_pg 6、
  tool_center_pg 3。
- 预览候选 82/85 Tool Runtime 协议实测：
  - 缺失/错误 Token → 401；正确 Token 执行成功；
  - 同一 Session `x=5` 后 `print(x)` → `5`；`/tmp` 文件跨调用保留；
  - 相同 `invocation_key` 两次执行，副作用计数仍为 1（缓存返回）；
  - 文件上传/列表/下载/hash/mime、执行读取输入、输出 Manifest；
  - `../escape`、`/abs`、`a/../../b`、NUL 路径 → 400；
  - 9 MiB 上传被拒绝；并发重复调用串行化且不重复执行；
  - 取消不存在 invocation → `cancel_requested`；关闭 Session 后 Pod 被删除。
- 预览候选 82/85 真实模型链路：Agent（`tools.code=true`）→ `code_run` →
  常驻 Runtime，`12345*6789=83915555`；invocation `SUCCEEDED` 且记录
  `invocation_key=tool-call:…:1:1`；API 文件上传/下载/坏路径 400；
  关闭 Session 后 Tool Session `CLOSED`、Pod 消失。
- NetworkPolicy 实测：Pod 直连 `1.1.1.1:443` 超时；集群内 DNS、Service
  （80→8080）与 `agentone-system:3128` 允许。
- Codex 复审修复实测（候选 85）：
  - 同一 `invocation_key` 两个并发请求：均 200，副作用计数为 1；
  - 预置 `*.part` 符号链接后上传：工作区外目标文件保持原内容；
  - `fence=4`/缺省头 → 409 `TOOL_LEASE_STALE`，`fence=5` → 200；
  - Token 过期 → 401 `TOKEN_EXPIRED`；停止后重建 Runtime 携带新 fence/Token 可继续执行；
  - 20 分钟前 STARTED 的 resident invocation 被维护线程回收为
    `UNKNOWN`（`runtime recovery: API interrupted`）；
  - Browser 请求级 allowlist：内部页面 0 拦截，PyPI 16 个非白名单子资源被拦截；
  - Browser 下载 >5 MiB 拒绝、工作区总量 >64 MiB 或 >128 文件拒绝；
  - 父任务 fence 绑定：workload token 携带 `fence`，`_job_context` 严格要求
    与当前 job `fence_token` 一致；code/browser 真实回合在严格模式下通过。
- 受控预览限制（生产发布前需设验收门槛）：Runtime 接管竞争与 Token 到期
  重建目前只在预览验证，生产发布前补并发接管/长会话过期专项验收；Browser
  下载大小检查保持“下载后校验”，后续可改为流式限额。
- Browser 持久运行时实测（候选 82）：
  - 打开内部 Service 页面（不走代理）与 GitHub/PyPI（经 Squid）均成功；
  - 跨导航保留 localStorage `agentone_persist=yes` 与 Cookie；
  - 截图 PNG 与 PDF 写入工作区并返回 Manifest（path/size/sha256/mime）；
  - 非法目标被 allowlist 拒绝；`upload` 的 `../` 路径被拒绝；
  - 关闭 Tool Session 后 Pod 删除。
- Browser 真实模型链路：Agent（`tools.browser=true`）→ `browser_open`
  （PyPI，screenshot）→ 返回“PyPI - The Python Package Index”，invocation
  `SUCCEEDED` 且 `output_manifest` 含截图 hash。

## 候选

- 预览镜像：`docker.io/agentone/phase1@sha256:38e56b1ce858e7284cc61558b1f001cc393ed1b7c514133518a170717681addd`
  （`v54-20261203-78`，API/Worker/Reconciler）。
- 生产仍为候选 63（v56）；v57 未发布生产，回退候选 62。

## 未完成/风险

- Browser 持久运行时已实现；CDP 不对外，复杂下载策略/上传配额/按 Tool
  Version 的 allowlist 配置留 v58。
- 文件仅在 Tool Session 工作区：上限为单文件 PUT/GET 8 MiB、Browser 下载
  5 MiB、工作区总量 64 MiB/128 文件（列表只展示前 128 项）。产物回写
  Agent Session/S3 属 v58；CephFS 共享工作区属 v59，两者分开推进。
- 运行中取消未支持（`/cancel` 仅对未开始调用生效）。
- Tool Session 未纳入 Ledger job，采用注册表 + 唯一索引 + advisory lock +
  lease_fence + Reconciler 的等价机制；v58 Gateway 统一时再评估迁移。
- `lease_fence` 已持久化并在绑定 Runtime 时递增，执行路径实际以短期 Token
  鉴权；多 Runtime 切换时再启用数值比较。
- 同一 Session 串行执行；显式并发模式未开放。
- 自定义工具版本仍只登记定义，不执行。
- 生产未发布 v57；未做生产回退演练。
