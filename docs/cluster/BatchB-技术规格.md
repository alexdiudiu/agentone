# Batch B 技术规格：客户应用接入与 Agent 能力恢复

日期：2026-11-21
状态：**规格/迁移/支持矩阵/验收清单已形成；WP1、WP2 核心与 WP3 BYO Container/固定代码/固定 Browser 工具已部署 v26 并完成 API、真实模型、真实浏览器、取消与故障收敛验收；Batch B 在既定单租户边界内完成**。
依据：用户 2026-11-21 Batch B 范围；`AgentOne-产品目标与功能基线.md`；`仓库基线与目录边界.md`；当前 HEAD `5a96027`。

## 1. 产品边界

Batch B 让客户业务应用把 AgentOne 发布的 Agent 接入自己的系统，并安全服务多个最终用户；同时恢复旧版主要 Agent 能力。继续单租户内测，但支持多个 owner、多个客户应用、多个最终用户。

三类身份必须分离：

1. **平台 owner/租户**：资源与账单归属；当前单租户、多 owner。
2. **控制台 developer/admin**：平台用户；developer 管自己的 Agent，admin 管账户/审计；不自动获得 owner 私有内容。
3. **客户应用的最终用户（end user）**：由客户业务系统断言；不在 AgentOne 注册，不使用控制台令牌。

客户负责消费者注册/登录/会员/订单/支付；AgentOne 负责应用调用鉴权、最终用户上下文、会话/数据隔离、Agent 执行与能力治理。

不做：通用消费者账户、完整多租户 IAM/SSO、计费、HA/多区域、公开 B2C 运营承诺、任意 MCP 市场、任意镜像/依赖。

## 2. 身份与调用模型

### 2.1 Customer Application

- `customer_applications(id, owner_id, name, state, created_at)`：owner 私有。
- 应用只可绑定**已发布且 ACTIVE 的 Deployment/Endpoint**；绑定关系是调用授权边界。
- 应用凭据是**服务端秘密**，只发给客户后端，不进入浏览器、不写入日志/证据。
- 一个应用可有多个凭据（轮换/撤销）；凭据可设置状态、过期、调用限额。
- 应用凭据不能访问 `/api/*` 控制台管理 API，只能访问其绑定的 Endpoint 调用面。

### 2.2 最终用户断言

- 客户后端在每次调用时设置：
  - `X-AgentOne-End-User: <稳定应用内用户标识>`（≤128，URL-safe）。
  - `X-AgentOne-Timestamp: <unix seconds>`。
  - `X-AgentOne-Signature: hex(HMAC-SHA256(app_credential, app_id + ':' + end_user + ':' + timestamp))`。
- 时间窗 ±300 秒；签名/时间窗失败 401。
- 浏览器不持有 app credential；参考客户端由客户示例后端签名并代理。
- 不同应用中的相同 `end_user` 不合并：作用域是 `(application_id, end_user_id)`。
- 旧的 deployment endpoint token 继续可用，但只代表 owner 级调用，不带最终用户隔离；新客户接入必须使用应用凭据。

### 2.3 Session / Execution / Workspace 归属

- `agent_sessions` 增 `application_id`、`end_user_id`（可空，兼容 Batch A 旧数据）。
- `agent_turns`、`agent_executions`、`usage_events`、`audit_events` 增应用/最终用户列，便于证据与计量。
- Endpoint 读取/创建/续接 Session 时必须同时校验 `deployment_id`、`application_id`、`end_user_id`。
- 资源 ID/会话 ID 本身不构成授权；所有读路径按作用域过滤。
- Workspace 前缀：
  - 应用会话：`apps/<app_id>/users/<end_user_id>/agents/<agent_id>/sessions/<session_id>/`
  - 旧 owner 会话：`agents/<agent_id>/sessions/<session_id>/`（保持不变）
- 工作负载令牌的 prefix 使用上述路径；数据 API 仍做目录边界检查。
- 服务实例与会话隔离：不要求每个最终用户独占长期运行实例；每个 Turn 使用独立运行时（Container/Cube/VM），Session 是数据库层固定版本上下文；运行时生命周期仍由 fenced 账本管理。

## 3. 数据模型与迁移

新增表（PostgreSQL，沿用 `CREATE TABLE IF NOT EXISTS` + `ALTER TABLE ... IF NOT EXISTS`）：

```sql
customer_applications(
  id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES platform_users(id),
  name TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
application_credentials(
  id TEXT PRIMARY KEY, application_id TEXT NOT NULL REFERENCES customer_applications(id),
  label TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL DEFAULT 'ACTIVE', expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
application_deployments(
  application_id TEXT NOT NULL REFERENCES customer_applications(id),
  deployment_id TEXT NOT NULL REFERENCES agent_deployments(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(application_id, deployment_id)
);
```

增量列：

- `agent_sessions(application_id, end_user_id)` + 索引 `(application_id,end_user_id,created_at)`。
- `agent_turns(application_id, end_user_id)`。
- `agent_executions(application_id, end_user_id)`。
- `usage_events(application_id, end_user_id)`。
- `audit_events(application_id, end_user_id)`。
- 可空列保证 Batch A 旧数据/旧 endpoint token 行为不变。

兼容策略：

- 旧 owner 直接创建的 Session 两列为 NULL，Workspace 前缀保持 `agents/...`。
- 旧 deployment token 继续通过 `deployment_by_token`，应用列为 NULL。
- 应用凭据只能用于绑定的 deployment；解绑/撤销后新请求 401/403。
- 迁移只增列/建表；部署前按 Batch A 流程备份，回退旧镜像可忽略新表/列。

## 4. 工作包 1：客户应用调用与最终用户隔离

交付物：

1. 应用/凭据/绑定 API 与持久化。
2. Endpoint 应用鉴权 + 最终用户签名断言。
3. Session/Turn/Execution/Workspace 应用/用户作用域；跨应用/跨用户负向测试。
4. 应用凭据撤销、调用限额、审计。
5. 参考客户端：浏览器 → 客户示例后端 → AgentOne Endpoint；两个最终用户，多轮、上传、下载、执行状态。
6. 控制台最小应用配置入口（创建应用、绑定 deployment、签发/撤销凭据、查看应用会话/用量）。

限额建议：应用每分钟请求数、每最终用户并发 Session、每 Session Turn 数沿用 Batch A 基础配额；应用级限额作为额外检查，默认值与实现一起记录。

## 5. 工作包 2：Memory / Skills / Knowledge / 固定 MCP

复用旧版语义、重写存储与执行边界：

- **Memory**：显式 KV、CAS/版本、来源、审计、删除；会话级 + 长期（owner+Agent）作用域；应用最终用户个人记忆作用域为 `(application_id,end_user_id,agent_id)`，不得默认与同 Agent 其他最终用户共享；共享知识与个人记忆分开授权；不做自动学习/向量语义记忆。
- **Skills**：版本化、显式选择、发布快照、运行证据；Skill 只提供指令文本，不授予工具/网络/数据权限；最多绑定固定版本数。
- **Knowledge**：最小词法检索、版本、出处、删除；应用共享知识与用户私有内容分域；检索结果先按权限过滤再返回。
- **固定 MCP**：先恢复一个真实受控只读 MCP；注册/绑定/调用/超时/错误/审计；服务端托管工具凭据；授权约束 application/end_user/agent/Revision；“网络可达”不等于授权；不扩展任意 MCP 市场；外部副作用保留幂等/未知结果语义，不盲目重试。
- 全部进入控制台配置、发布快照与运行详情；不只加后端接口。

旧版可复用语义（来源 `provider/`，实现需改 PostgreSQL/集群）：
- 长期 Memory：`long_memory.py`（CAS、receipts、tombstone、audit）、`memory_governance.py`、`long_memory_bindings.py`。
- 会话 KV / 能力调用：`capabilities.py` 的 namespace/binding/call ledger 语义。
- Skills：`skills.py`、`skill_bindings.py`（revision、immutable version、`SKILL.md`、system prompt compose、版本上限）。
- Knowledge：`knowledge.py`（document/version、lexical-v1 结果形状、tombstone）、`knowledge_bindings.py`。
- MCP：`mcp_catalog.py`、`mcp_remote_contract.py`/`bridge.py`（catalog/schema/annotation drift、TLS/身份校验、token scrub）、`external_capabilities.py`（连续 call ledger、PENDING/UNKNOWN、quota）。
- 必须替换：SQLite、SQLite-only SQL、`fcntl` 本地锁/本地 ledger 文件、Docker socket、宿主路径、单 worker 进程锁、模块级全局注册表。

## 6. 工作包 3：BYO 镜像与工具运行环境

### 6.1 BYO 镜像最小契约

- 固定 digest（`repo@sha256:...`），不允许可变 tag/latest；镜像来源 allowlist。
  现场实现：本地导入镜像用 `@sha256` 引用会触发 kubelet 拉取超时，v24 改为固定 tag + `imagePullPolicy=Never` + Pod imageID config digest 校验；效果是不可变且可诊断，但引用形式与最初规格不同。
- 启动/健康：镜像提供 `POST /healthz` 或 exec 探针；平台等待 READY。
- 输入/输出：平台注入固定 workspace + context；输出协议（stdin/stdout JSON 或本地 HTTP）必须版本化。
- 会话/取消/退出：明确哪些由客户 Loop 负责、哪些由平台负责；平台标准 Loop 与客户 Loop 二选一，禁止嵌套两个 Loop。
- 不向 guest 放平台 DB DSN、宿主凭据、长期模型 key、K8s service account；模型/工具通过短期工作负载令牌/平台代理。
- 当前 Batch A 的 `agent_turn` 方式（替换 command 执行 guest bootstrap）不是完整 BYO image 契约；工作包 3 需新增 runtime 适配/entrypoint/probe/exec/file 能力。
- 支持矩阵按 Container/Cube/VM 明确：镜像、模板、digest/指纹校验、探针、文件/exec、取消、网络；不宣称任意镜像可跑三后端。
- 先用一个可复现的最小 Agent 镜像完成真实接入。

### 6.2 代码/Browser 工具

- 复用旧版受控子环境设计，各一个固定模板和真实示例；与主 Loop 解耦。
- 取消/超时/授权/出口/资源回收到位；不开放任意依赖安装或任意公网。
- 不要求每个主运行时重复实现；明确通过平台 mailbox/代理调用。
- 旧版依赖 Docker socket/宿主锁/本地策略文件，必须替换为 K8s/Cube/KubeVirt 适配。
- **v26 实现状态**：代码工具使用固定 `code-tool:wp3-v1` 镜像与非 root/只读根盘/无 SA/无数据凭据沙箱；Browser 工具使用固定 `browser-tool:wp3-v2`（Chromium 130.0.6723.31），目标 allowlist、动作、下载目录、超时、取消与清理已验收；二者均已由真实模型经标准 Loop 调用。

## 7. 支持矩阵（当前事实）

| 维度 | Container | Cube microVM | KubeVirt VM |
| --- | --- | --- | --- |
| Batch A 单文件 Python turn | 已验收 | 已验收 | 已验收 |
| BYO 镜像 entrypoint/listen/health/IO | 已实现/已验收（v26） | 未实现 | 未实现 |
| 镜像 digest/template 指纹校验 | 已实现（tag+imageID config digest，v26） | 未实现（仅模板 ID） | 未实现 |
| 文件/exec/attach/mailbox | 文件已实现；exec/mailbox 未实现 | 未实现 | 未实现 |
| 应用/最终用户作用域 | 已实现（v16） | 已实现（v16） | 已实现（v16） |
| Memory/Skills/Knowledge/MCP | 核心已实现（v18） | 核心已实现（v18） | 核心已实现（v18） |
| 代码工具子环境 | 已实现/已验收（v26，固定 Python 镜像） | 未实现 | 未实现 |
| Browser 工具子环境 | 已实现/已验收（v26，固定 Chromium 130） | 未实现 | 未实现 |
| 用户 VPC | 支持 Multus | 不支持二层 | 支持 Multus |
| proxy-only / 临时根盘 | — | proxy-only、guest DNS 限制 | 根盘 ephemeral |

## 8. 统一验收清单（Batch B）

1. developer 发布 Agent，绑定 Skill、知识、固定 MCP，配置 Memory 作用域；发布快照可追溯。
2. 客户后端用应用凭据绑定 Endpoint；两个最终用户各完成多轮交互和文件处理。
3. 同应用用户 A/B 互不可读 Session/文件/个人 Memory；两个应用相同 end_user 隔离。
4. 新 Session 按策略读取个人长期 Memory；共享知识检索带出处，且权限过滤。
5. Skill/知识/Agent 新版本发布后，既有 Session 遵守冻结版本/数据可见性。
6. MCP 真实调用成功；未授权、超时、凭据撤销、错误响应正确。
7. BYO 镜像真实运行；代码与 Browser 工具各完成一个受控操作，验证取消和清理。
8. Container/microVM/VM 保留 Batch A 主流程；proxy-only/临时根盘限制 UI 如实提示。
9. PostgreSQL 独立库集成、真实浏览器主流程、跨应用/跨用户负向测试通过。
10. Worker/工具运行环境故障后任务、产物、用量、资源回收收敛、不重复。

### 验收状态（v26，2026-11-21）

| 项 | 状态 | 证据 |
| --- | --- | --- |
| 1 | 通过 | `wp2-regression-v26.json`、控制台能力绑定截图 |
| 2 | 通过 | `batch-b-browser-acceptance.json`（两个应用、Alice/Bob） |
| 3 | 通过 | 同文件 + WP1/参考客户端隔离步骤 |
| 4 | 通过 | `wp2-acceptance.json`、参考客户端长期 Memory |
| 5 | 通过 | `batch-b-browser-acceptance.json` 的 v1/v2 固定步骤 |
| 6 | 通过 | `wp2-regression-v26.json` 真实 MCP |
| 7 | 通过 | `wp3-byo-image.json`、`wp3-code-tool.json`、`wp3-browser-tool.json` |
| 8 | 通过 | `acceptance-v26.json`（Batch A 15 步三运行时主流程）+ `preflight-v26.json` |
| 9 | 通过 | PG 9/9、`batch-b-browser-acceptance.json`、WP1 负向 |
| 10 | 通过 | `worker-recovery-v26.json`、`code-tool-recovery.json`、`revocation-cancel.json` |

## 9. 实施顺序与当前状态

1. **Batch A 收尾**：Worker 恢复演练已通过；`.11` NodePort 定位为 Tailscale 访问路径缺陷（14/15 稳定）；FDB 可信绑定与 microVM 同节点端口约束按实际证据仍为未关闭/未验证。
2. **WP1**：已实现/部署 v16/验收（应用凭据、签名断言、Session/Workspace 隔离、参考客户端）；控制台新增最小“应用”页。
3. **WP2**：核心已实现/部署 v18/单批验收（Memory/Skills/Knowledge/固定 MCP）；v26 回归与 PostgreSQL 9/9 通过；完整页面未恢复。
4. **WP3**：BYO Container、固定代码工具与固定 Browser 工具已实现/部署 v26/验收（含真实模型、真实浏览器、取消与清理）；Cube/VM BYO 不支持。
5. **统一验收**：统一清单 1–10 项在本批范围内已有对应证据；Batch B 在单租户、BYO 仅 Container、固定 MCP/工具 allowlist 的边界内完成，不代表公开 B2C 或准商用承诺。
