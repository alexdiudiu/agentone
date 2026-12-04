# v58 Tool Gateway 与文件交换（第一增量）

日期：2026-12-03（第二增量 2026-12-04）。状态：文件交换已在预览候选 89 验证；内部 Tool Dispatcher、版本级执行策略、调用统计与统一审计已在**预览候选 93** 部署并完成接口级回归。对外网关实例与流量治理明确不做，见文末“范围收窄”。

## 已实现

### 1. Agent Session → Tool Session 输入

- `POST /api/runtime/tools/code/execute` 新增 `files.session_inputs`（≤16 个
  会话文件名）；API 读取 `session_files` 对应 S3 对象并上传到 Tool 工作区，
  文件名即工作区路径。
- 用户/应用上传会话文件时改为同步写入对象存储并记录 `object_key`，使
  Tool Runtime 输入读取不依赖 CephFS 文本接口。
- 输入大小仍受单文件 512 KiB（会话文件上限）与 Tool 上传 8 MiB 约束。

### 2. Tool Session → Agent Session 产物回写

- 执行请求 `files.outputs` 声明产物；`files.persist_outputs=true` 时 API：
  1. 从 Tool Runtime 下载产物并校验 SHA256；
  2. 路径扁平化（`a/b.png` → `a__b.png`），校验会话文件名；
  3. 单文件 ≤512 KiB、单次合计 ≤4 MiB、≤32 个；
  4. 写入 S3 staging、`commit_file(artifact=True, object_key=…)`，并同步用户
     工作区（当前版本 + 版本化副本）；
  5. 失败时标记 invocation `PARTIAL`、丢弃 staging，不写元数据。
- Browser 常驻动作（截图/PDF/下载）支持同样的 `files.persist_outputs`，
  产物进入会话文件。

### 3. 托管工具审计

- Code/Browser 常驻调用新增审计事件 `tool.code.run` / `tool.browser.run`：
  `tool_version_id`、`mode=managed`、`state`、耗时、输入字节、产物数量、
  invocation id；Remote MCP 已有 `mcp.call`，三类工具可按同一审计表检索。

## 验证

- 预览候选 89，真实模型链路：
  - 会话上传 `data.csv`（a,b 两列），Agent 调 `code_run` 传入
    `files=["data.csv"]`、`outputs=["summary.txt"]`（仅标准库 csv）；
  - Tool 读取 CSV 并写入 `summary.txt`，API 回写会话文件；
  - `GET /api/sessions/{id}/files` 出现 `data.csv/report.md/summary.txt`，
    `summary.txt` 内容为 `6`；
  - Browser `browser_open(persist=true)` 截图后，会话文件出现
    `screenshots__<ts>.png`；
  - 审计表可见 `tool.code.run`（SUCCEEDED，duration、outputs=1）。
- 本地标准组：250 passed、114 skipped、13 subtests。

## 未完成（v58 后续）

- 统一 Tool Gateway 路由层：inline/remote/managed 的统一入口、授权/审批/
  限流/错误码收敛；当前 Code/Browser 托管路径已统一，inline 工具仍在
  Harness 内、Remote MCP 走独立路由。
- 工具中心调用统计与 UI 证据面板。
- Tool Version 级网络/资源/配额策略生效（字段已在 Tool Version，执行端仍用
  平台默认）。
- 旧 code/browser 一次性路由与审批回归需在发布前重跑。

## 候选

- 预览镜像：`docker.io/agentone/phase1@sha256:bc831e43c8eb0f8c6c9f9fc37a1d34e9be7e70ffe74565c27cb154db1002ce4e`
  （`v54-20261204-93`，API/Worker/Reconciler）。
- 回退预览：候选 89 `sha256:100fb458…`（`v54-20261203-89`）。
- 生产仍为 v56 候选 63，未部署 v57/v58。

## 第二增量（2026-12-04，本地实现，未部署）

### 1. 内部 Tool Dispatcher

- 新增 `agentone/tool_gateway.py`，统一三类工具的执行语义：
  - 模式常量 `inline/remote/managed`；
  - 版本级执行策略 `resolve_policy`（超时、空闲 TTL、CPU/内存、Browser allowlist）；
  - 审批判定 `approval_required`（Agent 审批或 Tool Version 审批任一为真）；
  - 统一审计事件 `tool.invoke`，字段含 `tool_kind`、`mode`、`tool_version_id`、
    `state`、`duration_ms`、`input_bytes`、`outputs`、`invocation_id`、
    `action`、`error`、`code`；
  - 统一错误码载体 `GatewayError`。
- Code/Browser 托管路径改发 `tool.invoke`，不再写 `tool.code.run` /
  `tool.browser.run`；Remote MCP（内置与外部）也发同一事件，`mode=remote`。
  旧事件名在本版本不再写入，审计查询需改按 `tool.invoke` 或 `action` 过滤。
- 明确**不新建对外网关实例**：限流复用 v55 服务准入，租户路由与配额沿用现有
  接入层；Gateway 只做内部调度语义。

### 2. Tool Version 级执行策略生效

- 超时：Code 执行与 Browser 动作的 HTTP 超时按版本 `timeout_seconds` 计算
  （+30s 余量）；Browser 运行时自身上限 120s，策略值同步收敛到 120s。
- 空闲 TTL：Tool Session 创建/续期已按版本 `idle_ttl_seconds` 计算。
- 资源：`resource_profile` 的 `memory_limit/memory_request/cpu_limit/cpu_request`
  经格式校验后传入 Tool Runtime Pod；非法值回落平台默认（Code 512Mi/64Mi/1/100m，
  Browser 1Gi/256Mi/1/100m）。
- 网络：Browser 的 `network_policy.allow_hosts` 只能收窄平台 `BROWSER_ALLOW`，
  不能扩大；显式空列表表示全部拒绝（`BROWSER_DENY_ALL=1`）。
- 限制：Code 运行时仍未实现进程级硬超时（HTTP 断开不代表代码停止）；
  自定义 Tool Version 仍只登记定义、不执行；一次性 code/browser Job 路径
  仍用平台默认超时，策略只在常驻 Tool Session 路径生效。

### 3. 工具中心调用统计与证据

- `GET /api/tools/{id}/stats?days=7` 返回：
  - `summary`：调用数、成功/失败/运行中、成功率、P50/P95、输入/输出字节、最近调用；
  - `versions`：按 Tool Version 的调用数、成功率、时延、输入/输出字节；
  - `recent`：最近 10 次 invocation（状态、版本、Turn、产物数、时间）。
- 工具中心详情新增“调用统计（近 7 天）”卡片与最近调用表。
- 统计只覆盖托管 Code/Browser 的 `tool_invocations`；Remote MCP 已有独立
  调用表，统一审计事件可检索，但暂未并入该统计口径。

### 4. 验证

- **预览候选 93（2026-12-04）**：
  - `/health` 200；`/api/tools` 返回 2 个内置工具；
  - `/api/tools/builtin-code/stats?days=7` 与 `builtin-browser` 均 200，
    返回真实历史：Code 10 次调用（8 成功/2 失败，P50 9.9ms）、
    Browser 3 次调用（3 成功），含按版本统计与最近 10 次调用；
  - 修复内置工具 ID 路由：`/api/tools/builtin-code`、`/versions`、
    `/versions/builtin-code-v1` 均 200（候选 89/93 之前仅匹配十六进制 ID）。
- **PostgreSQL 组**：在预览 API Pod 内对独立 `agentone_tool_test` 数据库运行
  `tests.test_tool_center_pg` + `tests.test_tool_gateway`，14 项通过
  （含新增 `test_tool_usage_summary`）。
- **Tool Runtime 协议组**：在同一 Linux Pod 内运行
  `tests.test_tool_runtime`，12 项通过。
- **本地标准组**：macOS 本机 `248 passed, 114 skipped`，`test_tool_runtime`
  12 项因本机回环端口预检后的连接异常报错（同一 12 项在 Linux Pod 通过），
  不是代码失败；其余用例无回归。
- **未验证**：部署后的真实模型 `code_run`/`browser_open` 常驻链路、旧一次性
  code/browser 路由与审批、Browser 实际动作。下一轮发布前必须重跑。

### 5. 部署与回退

- 构建：候选 90–92 为路由/正则修正中间镜像，未作为最终发布；
  最终预览为候选 93 `sha256:bc831e43…`（API/Worker/Reconciler 同一 digest）。
- 分发：ebn0001/ebn0002/ebn0003/ecm0001 四节点均已导入并校验。
- 回退：部署前 YAML 备份在
  `/root/agentone-backups/preview-v58b-20261204-125027/`；回退镜像为候选 89
  `sha256:100fb458…`。本轮无表结构变更，未做数据库 dump。

### 6. 与路线调整的关系

- 按 [路线调整建议](AgentOne-路线调整与v62规划-20261204.md)，v58 收尾后 v59
  转入发布与状态治理；Workspace Mode 降为 v62 Workspace-lite，自动扩缩降到 v63。
- v58 的“统一 Gateway”限定为内部 Dispatcher，不做对外网关产品。
