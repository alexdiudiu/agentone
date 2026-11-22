# AgentOne 产品目标与功能基线

日期：2026-11-21
状态：**v0.2 基线（2026-11-21 Batch A 已冻结并开始实施）**。标注约定：【事实】=有文档/代码/验收依据；【建议】=我的判断；【已确认】=用户已决定。未把推测写成产品要求。
证据来源优先级：用户本轮已确认目标 → 原始产品定义（`/Users/sonelu/Documents/agent infra plane/projects/agentone/me2ai/`，2026-11-11）→ 旧版实验室实现 v0.3.0/v0.4.0-rc.1（本仓库 `provider/`、`console/`、`docs/`、`evidence/`）→ 新集群平台（`agentone/`、`deploy/`、`docs/cluster/`、`evidence/phase*`）。

## 0. 结论摘要

- **旧版 AgentOne 确实是一套已实现的产品 MVP，不只是底层任务平台**：v0.3.0 为正式稳定基线（VERSION=0.3.0，486 项回归），v0.4.0-rc.1 为已部署候选（schema22，594 项工程回归 + 19 项隔离 DOM），已有 Agent 接入/草稿/发布/会话/Workspace/Memory/知识/Skills/MCP/Browser/代码/Deployment-Endpoint 等能力；正式 v0.4.0 与真实浏览器双角色/窄屏验收尚未完成（`README.md`、`docs/v0.4/版本规划与实施状态.md`、`evidence/v04/v46-closure.json`）。
- **当前集群版是“多节点安全执行底座”，不是旧版产品层**：用户可见只有登录、Agent CRUD、一次性命令任务与日志；发布版本、Endpoint、会话、Workspace 版本、Memory、知识、Skills、MCP、Browser、模型连接、配额/租户均未迁移（对照见 §4）。
- **最终目标不是二选一**：目标产品 = 旧版产品语义（Agent/版本/发布/会话/执行/能力/证据）+ 集群新增底座（K8s/Cube/KubeVirt、Ceph、VPC/受控出口、fenced 恢复、多租户、Web 管理）。基础设施能力应作为 Runtime 网络/策略与数据面出现，而不是直接变成用户功能菜单。
- 建议下一个完整批次先做**“Agent 服务最小闭环”**（接入→不可变版本→发布/Endpoint→会话→执行→Workspace→模型→证据，含控制台），暂不把 MCP/Browser/代码/知识/Skills/多租户 IAM 一起塞入；范围与优先级需用户确认（§6、§7）。

## 1. 产品定位与完整流程

### 1.1 定位（已确认事实）

- 原始产品定义：`agentone` 是面向企业客户的 **Agent 构建、接入、部署、运行与运营平台**，统一支持 BYO（客户保留 Loop/业务语义）与 Managed（模板+配置，平台提供版本化 Harness），对标火山 AgentKit、AWS AgentCore、阿里云 AgentRun；产品域为 Runtime、Agent Harness、独立组件服务、平台公共能力（`product-definition.md` §1/§5；`standard-function-catalog.md` 产品结构）。
- 旧版实验室实现：可信内网、单机、低并发的**开发者 MVP**，面向 Agent 开发者、管理员和体验者；明确不适合公众自助、商用承诺、高并发、任意依赖/出网、通用市场、组织/复杂权限（`docs/product-guide/02-产品介绍.md:7,19-23,80-84`；`docs/product-guide/01-产品状态评审.md:9-21`）。
- 用户本轮确认：Agent 是用户长期拥有和管理的资源；统一支持 Container/microVM/VM；Kubernetes 编排、Cube 管理 microVM；持久文件/块/对象来自 Ceph；具备多租户、VPC、受控出口和 Web 管理能力。

### 1.2 目标用户（建议以原始定义为准）

平台管理员、租户管理员、租户开发者、Agent 构建者、Agent 运营者、客户应用（系统身份）、最终用户（经客户应用/Endpoint）（`product-definition.md` §4）。
旧版实际只落地了 **开发者 / 管理员 / 体验者** 三类本地账户，角色仅 developer/admin/reviewer，无租户/组织（`console/accounts.py`；`docs/v0.4/版本规划与实施状态.md:9`）。

### 1.3 完整用户流程

**目标流程（原始定义，已确认）**：
`来源（代码/镜像/Harness）→ Agent Asset/Version → 创建 Runtime（产品侧 Agent Service）→ 配置模型/运行/组件/网络/授权 → 校验/调试 → 发布 Service Revision → 获得 Endpoint → 客户应用创建/续接 Session → 创建 Execution → 分配 Runtime（Agent Loop/Tool Runtime）→ 返回结果与 Evidence → 运营观察/回退`（`product-definition.md` §6/§7.1/§7.2）。

**旧版实际流程（已实现）**：
登录 → 我的 Agent → 选择配置式/BYO → 编辑指令或上传单文件代码 → 选择 Runtime 与能力 → 调试（独立快照）→ 发布不可变版本/设默认 → 会话多轮协作（文件、记忆、工具）→ v0.4 将发布部署为 Deployment/稳定 Endpoint（先建会话再提交 turn）（`docs/product-guide/03-操作手册.md:68-101`；`docs/v0.4/V4-2A-Deployment与Endpoint核心规格.md:7,11`）。

**集群当前流程**：
登录 → 创建 Agent（container/cube/vm）→ 提交一条 shell 命令 → 查看任务状态/日志/取消（`agentone/api.py:21-114`）。**不构成产品闭环**。

## 2. 核心资源关系

| 概念 | 旧版是否存在 | 集群当前 | 目标语义 / 备注 |
| --- | --- | --- | --- |
| 用户 / Owner | 有；owner 隔离 | `platform_users`，tenant=user_id | 目标含租户/项目/角色；旧版无租户（待确认首发是否引入） |
| Agent | 有：资产+草稿+发布 | 有：CRUD + spec | 目标区分 Agent Asset、Agent Version、Agent Service（Runtime）；集群 Agent 目前只是“运行时引用记录” |
| Agent Version / Harness | 有：发布版本；v0.4 Harness 制品/版本 | 无 | Harness 在旧文档中一词两义（运行配置包 vs 可复用应用制品），需统一术语 |
| Service / Publication / Revision | 有：publication（不可变） | 无 | 目标 Service Revision 是执行可追溯的不可变快照 |
| Deployment / Endpoint | 有（v0.4）：固定 Agent+发布+代次，稳定调用入口 | 无 | 目标 Endpoint 绑定 Revision 与调用授权 |
| Session | 有：固定发布版本的多轮上下文 | 无（只有一次性任务） | 目标 Session 不等于 Execution，可含多个 Execution |
| Execution / Task | 有：turn/execution/job | 有：`ledger_jobs` + 任务状态机 | 目标区分 Product Execution 与 Provider Infra Execution；集群任务更接近 Infra Execution |
| Workspace / Artifact | 有：会话级文件版本、提交/保留、下载 | 有：每用户 files/objects，无会话/版本 | 目标 Workspace 归属 Agent/会话，Artifact 是显式产物；当前用户级存储不能替代 |
| Memory | 有：会话 KV + 长期 KV（owner+Agent，显式、CAS、删除） | 无 | 不是对话历史；不是向量语义记忆 |
| Knowledge / RAG | 有（v0.4）：owner 私有文档、词法检索、出处 | 无 | 明确非向量/非自动学习 |
| Skills | 有（v0.4）：方法说明、版本、Harness 显式选择 | 无 | Skills 不授予工具/网络/权限 |
| Tools / MCP | 有：固定 MCP/远程 TLS MCP/业务只读 MCP | 无（仅统一出口代理） | 目标需 Capability Binding、逐调用授权、审计 |
| Browser / Code 子环境 | 有：独立模板、主子租约；生产启用条件受限 | 无（三类主运行时 shell） | 目标作为 Tool Runtime，与 Agent Loop Runtime 解耦 |
| Runtime / Provider / Template | 有：Provider 管理、模板、三种后端 | 有：三后端；模板仅引用注册 | 目标 Runtime 是产品侧 Agent Service 名称，底层实例为 Runtime Instance |
| 网络 / VPC / 出口 | 旧版有私有网络/能力出口；无用户 VPC | 有：VPC/grants、受控出口代理 | 目标作为 Runtime 网络配置/策略；VPC 是底座能力，是否独立用户入口待定 |
| 存储 | SQLite + 本地产物 | Ceph RBD/CephFS/RGW | 目标持久文件/块/对象；需映射到 Workspace/Artifact/Knowledge/Memory |
| 配额 / 授权 | 有：owner grants、Agent/发布/部署/能力次数上限 | 无（仅资源池/VLAN/IP） | 目标租户/项目/服务/能力/数据范围授权 |
| 证据 / Usage | 有：执行、工具、模型用量、审计 | 有：任务账本/日志/回收；无产品视图 | 目标 Evidence 可按 Revision/Session/Execution 反查 |

【待确认概念】租户/项目模型；Runtime 与 Agent Service 的最终命名；集群 Agent 是否升级为“Asset+Service”双对象；用户 VPC 是否作为 Runtime 的可配置网络；Memory 是否进入首发批次。

## 3. 旧版功能清单（带依据）

状态口径：**正式**=已部署且有验收证据；**候选正式**=v0.4.0-rc.1 已部署但正式版/页面验收未完成；**条件启用**=代码存在但默认 `planned`/需运维配置或仅固定样例；**实验**=仅特定实验 owner/预置服务；**未实现/暂缓**=明确非目标。

| # | 功能 | 状态 | 代码/接口依据 | 验收依据 |
| --- | --- | --- | --- | --- |
| 1 | Agent 创建、指令/配置、草稿、调试 | 正式 | `provider/conversations.py`、`drafts.py`、`agent_domain.py`；`/agentone/v2/products|drafts`；UI agents/editor | v0.3.0 486 项；`docs/v0.3/v0.3.0-部署与交付记录.md` |
| 2 | 配置式 Standard Loop + 单文件 Python BYO（固定依赖 stdlib/LangGraph） | 正式 | `agent_runner.py`、`harness_contract.py`、`dependency_profiles.json` | 同上；`docs/P4.5A2-验证与交付记录.md` |
| 3 | 三类运行时统一准入/租约/回收 | 正式 | `adapter.py`、`cube.py`、`vm.py`、`planner.py`、`resource_ledger.py` | v0.3.0；`docs/P3-验证与交付记录.md` |
| 4 | 不可变发布版本、默认发布、旧会话固定版本 | 正式 | `products.py`、`publication_policy.py`；`/publications` | v0.3.0；`docs/product-guide/03-操作手册.md:98-101` |
| 5 | 会话/Turn、多轮、停止、刷新恢复 | 正式 | `conversations.py`、`sessions.py`、`conversation_api.py` | v0.3.0；P5B 真实 CSV 闭环 |
| 6 | Workspace：会话文件版本、提交、预览/下载 | 正式 | `conversations.py` workspace、`/workspace`、`/files/{name}` | v0.3.0；P5B |
| 7 | 会话 KV + 长期 KV（显式、CAS、来源、删除/恢复门禁） | 正式 | `long_memory.py`、`long_memory_api.py`、`memory_governance.py` | v0.3.0 V3-4；P6 恢复演练 |
| 8 | Provider/模板/能力服务管理（管理员） | 正式 | `infra_registry*.py`、`harness_api.py`、`capability_services.py` | v0.3.0；`test_platform_bff.py` |
| 9 | Browser 子沙箱与域名策略 | 条件启用 | `browser_*.py`；Harness 能力装配 | 真实 Chromium 公网/隔离链通过；生产入口未全开；v0.4 页面验收未完成 |
| 10 | 代码子沙箱（独立 Container、无网、取消/恢复） | 条件启用 | `code_adapter.py`、`code_runtime.py` | V3-3C 真实通过；入口随能力启用 |
| 11 | 固定远程 TLS MCP / 平台 MCP | 正式（固定规格） | `mcp_*`、`mcp_remote_*` | v0.3.0 正式部署真实调用；任意 MCP 未实现 |
| 12 | v0.4 Harness 应用制品/版本/作者入口 | 候选正式 | `harness_definitions*.py`、`harness_bindings.py`；UI library | V4-1A/1B；594 回归 |
| 13 | v0.4 Deployment/Endpoint（固定版本、会话/turn、幂等） | 候选正式 | `deployments.py`、`deployments_api.py`；UI services | V4-2A/2B/2C；`evidence/v04/v42c-runtime.json` |
| 14 | v0.4 运行关系详情 | 候选正式 | `runtime_relations.py`；UI runtime_relations | V4-3A/3B；真实故障定位 |
| 15 | v0.4 Skills（版本、Harness 显式装配、标准 Loop 自动装载） | 候选正式 | `skills.py`、`skills_api.py`、`skill_bindings.py` | V4-4A/4B；`v46-runtime.json` skill_loaded |
| 16 | v0.4 最小知识（词法检索、版本/段落出处、删除墓碑） | 候选正式/条件 | `knowledge.py`、`knowledge_bindings.py`；UI knowledge | V4-5A；真实 VM 出处核验 |
| 17 | v0.4 受控业务 MCP（固定只读、政策） | 条件启用 | `business_*.py`；`harness_contract.py` 默认 planned | 官方 MCP SDK + 合成费控；需运维配置启用 |
| 18 | 模型连接与真实模型调用（服务端凭据） | 正式（单模型/实验 owner 限制见 P4.5B3） | `model_backend_v2.py`、`model_bridge_v2.py` | v0.3/v0.4 真实调用；4 次 v0.4 任务 |
| 19 | 本地账户、owner 隔离、开发者/管理员 | 正式 | `console/accounts.py`、`provider/db.py` | v0.3 双角色；无租户/SSO |
| 20 | 生命周期：下线/恢复/停止/归档/删除标记；会话关闭/清理 | 正式 | `lifecycle.py`、`products.py` | v0.3 V3-5 |
| 21 | 基础用量（执行/模型/Token/工具次数） | 正式 | `resource_ledger.py`、Usage API；UI settings | v0.3；无金额账单 |
| 22 | 配额与能力授权 | 正式（基础） | `agent_domain.py`、`products.py`、`capability_limits.py` | v0.3；4 Agent/8 发布等 |
| 23 | 备份/恢复/迁移/重启恢复 | 正式 | `deploy/p6`、`validation/v03_memory_restore.py` | P6 备份恢复；v0.3 恢复门禁 |
| 24 | 多节点调度/弹性/HA/多租户 IAM/SSO/计费/流量治理 | 未实现/暂缓 | v0.4 状态与 v0.3 规划明确暂缓 | 无验收，不能宣称 |
| 25 | 公众自助注册、组织/团队、复杂 RBAC | 未实现 | 旧版预建账户；v0.4 暂缓 | 无 |
| 26 | 流式输出、运行中插话、会话分叉、多 Agent 编排、通用 MCP 市场、向量 RAG | 未实现/暂缓 | `docs/product-guide/01-产品状态评审.md:34`；BYO 路线“MVP 后” | 无 |

## 4. 集群版差距（旧版功能逐项）

证据说明：✅=有真实验收证据；◐=代码实现/部分验收；✗=缺失/退化。

| 旧版能力 | 集群状态 | 依据 |
| --- | --- | --- |
| Agent 创建/配置 | ◐ 仅有 Agent CRUD + runtime_kind/spec，无草稿/指令/能力配置 | `agentone/store.py:22-40`；`api.py:452-475` |
| 发布版本/不可变 Revision | ✗ | 集群无版本表/发布 API |
| Deployment/Endpoint | ✗ | 集群无 |
| 会话/多轮 | ✗（一次性 command） | `api.py:477-487`；`worker.py` |
| Workspace（会话级版本/产物） | ✗/退化：每用户 files/objects，无会话归属/版本 | `files.py`、`storage.py`；对比旧 `conversations.py` workspace |
| Memory（会话+长期 KV） | ✗ | 集群无 |
| 知识/RAG、Skills | ✗ | 集群无 |
| MCP/工具、Browser、代码子沙箱 | ✗/退化：只有三类主运行时 shell；出口代理不是 MCP 网关 | `runtime.py`；`deploy/phase3/egress-proxy.yaml` |
| 模型连接与调用 | ✗ | `agentone/` 无模型模块 |
| Provider/模板/能力服务 | ◐ 模板仅是镜像/模板引用，无验证/健康/装配 | `store.py:14-21,110-141` |
| 账户/角色/租户 | ◐ `platform_users(role)`，role 不参与鉴权；tenant=user_id；单管理员种子 | `store.py:7-13,49-70`；`api.py:_principal` |
| 配额/能力授权 | ✗（仅资源 caps 与 VPC/IP 池） | `runtime.py` resources；`vpc.py` |
| 生命周期 | ◐ 任务取消/释放/恢复强；无 Agent/会话/发布生命周期 | `worker.py`；`api.py:538-570` |
| 观测与证据 | ◐ 任务账本/日志/回收强；无产品级运行关系/用量/审计页面 | `docs/cluster/P1/P3`；`evidence/phase1|3` |
| 三类运行时 | ✅ 真实集群化（K8s/KubeVirt/Cube），但 VM 根盘 ephemeral、microVM 无 VPC L2/guest DNS | `evidence/phase2/.../runtimes.txt`；`P3-验收报告.md §6/§8` |
| VPC/隔离/出口 | ✅ 集群新增：VLAN 账本、Multus/Whereabouts、授权、防伪、两阶段回收、VLAN199 代理、NetworkPolicy | `evidence/phase3/2026-11-21*` |
| 工作负载凭证/数据 API | ✅ 集群新增：HMAC 短期令牌、前缀授权、续期/撤销 | `credential-rotation.txt`；`files-scope.txt` |
| Ceph 文件/块/对象 | ✅ 已接入（RBD/CephFS/RGW）；但语义是“每用户”而非 Workspace/Artifact | `storage.py`、`files.py`、`runtime.py` |
| 多租户/VPC/Web 管理 | ◐ VPC/Web 管理已有；多租户 IAM/角色/配额未实现 | 用户确认目标；`store.py` |

## 5. 最终产品目标（三类，勿混）

### A. 恢复旧版能力（产品语义，不是原样搬代码）

1. Agent 接入（BYO+配置式）与不可变版本；2. 发布/Revision/Deployment/Endpoint；3. Session/Turn/Execution 与固定版本；4. Workspace/Artifact（会话级版本、提交、下载）；5. Memory（显式 KV，非自动语义记忆）；6. 能力：模型连接、固定 MCP、Skills、知识（词法）、Browser/代码子沙箱（按能力启用）；7. 生命周期（下线/停止/归档/删除标记、会话清理）；8. 基础用量/配额/owner 隔离；9. 控制台主路径与双角色。
【建议】优先恢复“能形成用户闭环”的 1–5+6 中模型连接；Browser/知识/业务 MCP 等按能力批次恢复，避免一次铺开。

### B. 集群化新增能力（底座/产品化）

K8s 多节点编排与恢复；Container/microVM/VM 统一供给；Ceph 文件/块/对象；用户 VPC、二层授权与隔离；统一受控出口（含 microVM proxy-only）；短期工作负载凭证与数据 API 授权；fenced 任务账本/租约/回收；多租户/项目隔离；Web 管理；可观测/计量基础。
【建议】这些中只有“Runtime 网络/数据访问策略、配额/用量、服务状态”应出现在产品 UI；VPC VLAN、fencing、netd 规则、Squid 白名单属于运维/底座，不直接做成用户功能。

### C. 准商用要求（当前均未达到）

IAM/租户/组织/SSO、细粒度 RBAC/审计；配额/计量/计费；HA/多副本/容灾/备份恢复 SLA；监控告警/SLO/容量；数据保留/删除/合规；升级/回滚/灰度；安全评估与渗透；支持与运维流程；真实客户试用/留存证据。
旧版明确“单机低并发、内网 HTTP、无生产 SLO/HA/SSO”，集群版当前单实例 PostgreSQL/单管理员令牌/无外部备份，均不能宣称准商用。

## 6. 建议的下一阶段完整交付范围

【建议，待用户决定】先交付 **Batch A：Agent 服务最小闭环（集群版）**，一个用户可完整操作、可验收的纵向切片：

1. **产品对象与持久化**：租户/用户（首发可单租户）、Agent Asset、Agent Version、Service/Publication（不可变）、Deployment/Endpoint、Session、Execution、Workspace、Model Connection；映射到 PostgreSQL 表并保留旧版不可变/owner 隔离语义。
2. **作者路径**：先支持 **BYO 单文件 Python + 配置式 Standard Loop 二选一**（建议两者都保留，若必须裁剪见 §7-Q2）；草稿/调试/发布；版本固定。
3. **运行路径**：Session→Turn→Execution→现有 fenced 任务账本→三运行时（Container/Cube/VM）；取消/超时/恢复/回收沿用 P1/P3 已验收机制。
4. **Endpoint/调用**：固定 Revision 的调用入口，创建/续接 Session，提交 Turn，查询结果/证据；Bearer/调用授权。
5. **Workspace/Artifact**：会话级 CephFS 工作区（版本、提交、预览/下载）；将现有每用户 files/objects 保留为数据 API，Workspace 作为会话视图。
6. **模型连接**：一个真实模型（服务端凭据），按执行计量；配额与错误分类。
7. **控制台**：我的 Agent、编辑/版本、发布/服务、会话与执行、工作文件、用量；保留现有任务/日志作为运行详情。
8. **证据与运维**：每个 Execution 可反查 Revision/Runtime/文件/模型调用；升级/回滚/备份演练；单租户内测说明。

**明确不在 Batch A**：MCP/Browser/代码子沙箱/知识/Skills/长期 Memory（若用户要求 Memory 进入首发，见 Q2）、多租户 IAM/SSO、计费、HA/多区域、VPC 用户自助页面（先作为 Runtime 网络配置/管理员能力）。

**用户可操作验收流程（建议）**：
1. 管理员预建账户；开发者登录 Web。
2. 新建 Agent（示例 CSV BYO 或配置式），保存草稿，调试一次。
3. 发布 v1，部署为服务，获得 Endpoint；旧会话固定 v1。
4. 新建会话，上传 CSV，发送 3 轮消息（真实模型），下载 report；查看执行/文件/用量。
5. 发布 v2（改指令/代码），确认旧会话仍用 v1，新会话用 v2。
6. 取消一个运行中的执行；重启 Worker/控制面后确认恢复与资源回收，无残留。
7. 管理员验证 owner 隔离、配额拒绝、Endpoint 未授权拒绝。
证据：验收脚本、HTTP 记录、UI 截图、执行/账本/资源回收快照、升级/回滚记录。

## 7. 已确认决定与剩余问题

### 7.1 已确认（2026-11-21）

- **产品基线**：采用 2026-11-11 产品定义与标准功能清单（BYO+Managed、Runtime=Agent Service、4 产品域）。2026-08 收敛计划仅作历史架构参考。
- **首批恢复范围**：主闭环优先——Agent 接入/版本/发布/Endpoint/会话/执行/Workspace/模型连接/基础用量；Memory、知识、Skills、MCP、Browser、代码子沙箱后续批次。
- **租户与权限起点**：单租户 + developer/admin 双角色 + owner 隔离；多租户/项目/RBAC/SSO 后置到准商用批次。
- **集群新增能力形态**：VPC、受控出口、工作负载凭证作为 Agent/Runtime 的网络与数据策略；VLAN/fencing/白名单细节由平台管理，不做独立 VPC 产品页面。

### 7.2 仍需决定

- **准商用门槛**：IAM/SSO/配额计费/HA/DR/SLO 是作为下一个独立阶段，还是并入 Batch A 之后的同一大阶段？（建议独立阶段，先完成单租户内测。）
- **Batch A 详细范围**：§6 的“主闭环”清单是否按建议冻结，尤其是配置式 Loop 与 BYO 是否都进入首批（建议都保留，至少 BYO+一个配置式模板）。
- **VPC 与 microVM 边界**：microVM 当前不支持 VPC 二层、guest 本地 DNS 不可用；是否接受“首发 microVM 仅统一代理出口、不承诺 VPC 二层”。

### 7.3 原问题记录（供追溯）

- **Q1 产品基线采用哪份？** 建议以 2026-11-11 `product-definition.md` + 标准功能清单为准（BYO+Managed、Runtime=Agent Service、4 产品域）；2026-08 收敛计划作为历史架构参考。若采用收敛计划的“AgentOne 前台 + Infra Plane 后台、仅 Custom Agent 镜像/Git”，产品范围会明显不同。
- **Q2 旧版恢复范围？** 建议 Batch A 只做主闭环（Agent/版本/发布/Endpoint/会话/执行/Workspace/模型），Memory/知识/Skills/MCP/Browser/代码放后续能力批次；是否同意？还是要求 Memory/知识等进入首发？
- **Q3 租户与权限起点？** 建议首发单租户/双角色（developer/admin）+ owner 隔离，多租户/项目/RBAC/SSO 作为准商用批次；还是首发即要求多租户？
- **Q4 集群新增能力的用户形态？** 建议 VPC/出口/凭证作为 Agent/Runtime 的网络与数据策略（用户可见“网络/访问”配置，但 VLAN/fencing/白名单不暴露）；还是先仅管理员运维，不做用户配置？

## 8. 证据索引

- 产品目标：`/Users/sonelu/Documents/agent infra plane/projects/agentone/me2ai/product-definition.md`、`standard-function-catalog.md`、`docs/AGENT_INFRA_PLANE_2027_MASTER_PLAN.md`（草案）、`docs/AGENT_ONE_CONVERGENCE_PLAN.md`（历史）。
- 旧版产品/交付：`README.md`、`docs/product-guide/01-04`、`docs/v0.3/规划交付状态.md`、`docs/v0.3/v0.3.0-部署与交付记录.md`、`docs/v0.4/版本规划与实施状态.md`、`docs/v0.4/V4-6-真实运行与候选部署记录.md`、`evidence/v04/v46-closure.json`。
- 旧版代码：`provider/`（agent/conversation/deployment/harness/skills/knowledge/memory/mcp/browser/code/runtime）、`console/v2_*`。
- 集群版：`agentone/`、`deploy/phase1|phase3`、`docs/cluster/P1-P3报告`、`docs/cluster/P3-验收报告.md`、`evidence/phase1|phase2|phase3`。
- 旧版测试：`validation/v04_tests.py`（594）、`validation/v04_resources_preview.py`、`validation/v04_candidate_resources.py`、`evidence/v04/*.json`。


## 9. Batch A 冻结范围与验收清单（2026-11-21）

以本节为准；§6 为冻结前的建议记录。Batch A 只代表“主闭环完成”，不代表旧版全部能力恢复，也不代表准商用。

### 9.1 冻结边界

1. **两种接入都保留**：配置式 Standard Loop 与单文件 Python BYO 各完成一条真实主路径；不扩展任意依赖、任意镜像、通用模板市场。
2. **主闭环**：Agent 草稿/调试 → 不可变版本 → 发布/Deployment/Endpoint → Session/Turn/Execution → 会话级 Workspace/Artifact → 真实模型连接 → 基础用量 → 控制台。
3. **单租户多 owner**：developer/admin 角色参与鉴权；owner 私有资源不因单租户共享；现有资源归属不破坏。
4. **本批安全/治理**：基础配额、越权拒绝、凭据保护、必要审计；完整多租户 IAM/SSO、计费、HA/DR/SLO 单独阶段。
5. **microVM**：接受 proxy-only，不承诺二层 VPC/guest DNS；但真实模型、数据 API、Workspace 读写、长任务凭证续期必须可用，UI 如实提示限制。
6. **CSV 验收**：不使用预置结果；配置式与 BYO 各自用其能力真实处理用户上传的 CSV（本批不含独立代码子沙箱）。
7. **版本路由**：发布与 Endpoint 切换分离；切换后新会话用新版本，旧会话固定原版本；执行证据可追溯实际版本。
8. **三运行时主路径**：Container/microVM/VM 都要跑真实产品主路径；Web 验收至少配置式+BYO，并补三运行时兼容验收；不能只用底层 shell 任务。
9. **复用旧版语义/模块**：优先复用 `provider/` 已验证的协议、状态机与产品语义；替换 SQLite/单机锁/本地存储/Docker-宿主运行时依赖，不另造含义不同的产品。
10. **网络遗留**：两项待收口问题继续在清单，结合端点管理完成；完成前仅限受控内部测试。

### 9.2 Batch A 交付物

- 产品数据模型（PostgreSQL）：owner/role、Agent、Draft、Version、Publication、Deployment、Endpoint、Session、Turn、Execution、Workspace 文件/版本、Artifact、Model Connection 引用、Quota、Usage、Audit。
- 作者路径：配置式草稿/调试；BYO 单文件上传/校验/调试；不可变版本；发布；Deployment/Endpoint；版本切换。
- 运行路径：Turn → Execution → 现有 fenced 任务账本 → 三运行时；真实模型调用；取消/超时/恢复/回收；凭证续期。
- 数据路径：会话级 Workspace（CephFS），上传/读取/提交/下载/Artifact；数据 API 前缀授权；microVM 通过节点 NodePort 访问数据 API。
- 控制台：我的 Agent、编辑/调试、版本、发布/服务、会话、工作文件、用量；admin 用户管理/审计查看；microVM 限制提示。
- 证据：真实浏览器操作、数据库集成测试、三运行时兼容、故障恢复与资源回收；未完成项清单。

### 9.3 用户可操作验收流程

1. admin 建两个 owner（developer）账户；分别登录，确认彼此 Agent/会话不可见。
2. 开发者 A 创建配置式 Agent，编辑指令，调试，发布 v1，部署 Endpoint。
3. 新建 Session，上传 CSV，发送 3 轮（真实模型），下载 report/Artifact；查看执行证据与用量。
4. 开发者 B 用 BYO 单文件 Python 完成同类 CSV 处理（真实文件、真实模型），发布/部署/会话验收。
5. 发布 v2 后切换 Endpoint；旧 Session 仍固定 v1，新 Session 使用 v2；执行证据显示实际版本。
6. 同一 Agent 分别用 Container/microVM/VM 跑 Turn；microVM 代理/数据 API/Workspace/凭证续期通过，UI 显示其限制。
7. 取消运行、重启 worker/控制面、删除会话；确认恢复/回收/审计/配额拒绝与越权拒绝。
8. admin 查看审计与用量，不自动获得 owner 私有内容。

### 9.4 外部依赖（需提前提供，其余工作并行）

- **真实模型连接**：Anthropic 兼容 `base_url`、模型名、API Key（或一个可用模型网关）；需要把域名加入统一出口允许列表。凭据只进 Kubernetes Secret，不打印、不入库明文、不提交。
- **浏览器验收入口**：可从工作站访问的 Web 地址（NodePort 或反代）与测试账户；真实浏览器/窄屏证据由本批生成。
- **邮件/SSO/计费**不在本批。

## 10. Batch A 实施进展（2026-11-21）

- 代码实施记录：`docs/cluster/BatchA-实施进展.md`、`docs/cluster/部署执行记录.md` 同日条目。
- 已完成：产品对象/PostgreSQL 持久化、owner 隔离、不可变版本与 Session 固定、Deployment/Endpoint、Session/Turn/Execution、Workspace/Artifact 与文件版本、配置式与 BYO 主路径、模型代理与短期凭证、控制台主路径、基础配额/审计、恢复收口。
- 已部署：`agentone/phase1:batch-a-v32` 四节点，api/worker/reconciler 0 重启；入口 `http://172.16.3.14:30088/`。v16–v18 含 Batch B WP1 客户应用/最终用户隔离与 WP2 Memory/Skills/Knowledge/固定 MCP 核心；v26 含 WP3 BYO Container、固定代码工具与固定 Browser 工具。
- 已验收：三运行时预检（container 3.12.16 / microVM 3.12.12 / VM 3.10.12）、PostgreSQL 集成 6/6、API 完整验收（配置式 3 轮、BYO、v2 切换、owner 隔离、配额、Endpoint、取消、三运行时）；真实浏览器双角色/窄屏验收已通过（见 `BatchA-验收报告.md` §6）。
- 未完成：旧 provider/console 红色基线未修复；microVM proxy-only、VM ephemeral 根盘、单模型连接等限制保留。
- 证据口径见 `BatchA-验收报告.md` 与 `evidence/batch-a/2026-11-21/`。
- **Batch B**：规格 `BatchB-技术规格.md`；WP1 客户应用/最终用户隔离、WP2 Memory/Skills/Knowledge/固定 MCP 核心、WP3 BYO Container/固定代码工具/固定 Browser 工具均已实现、部署 v26/v32 并完成验收；Batch B 在单租户、BYO 仅 Container、固定 MCP/工具 allowlist 边界内完成（`BatchB-实施报告.md`）。
