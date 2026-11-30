# Claude 接续：v47 预热池与 v42 两轨检索预览验收（2026-11-29）

本记录续 [Claude 开发接手](Claude-开发接手-2026-11-29.md)，只陈述本轮实际完成的实现、部署与现场验收。正式环境未升级；正式仍为 2026-11-28 发布摘要 `sha256:118023f3d017897b2310c377e4213ea219bee46692084323d153959dd3233cfc`。

## 已实现（工作区）

### 两轨 Memory 检索与作用域 TTL

- 显式 KV 项与 ACTIVE 事实分别做 PG 词法召回与 Qdrant 语义召回，RRF 合并，精确 key 加权；候选按 PG 当前 `state/revision/content_sha256` 与作用域复读，返回 kind、id、revision、来源。
- 精确 key 从子串匹配改为 ASCII 词边界匹配，修正 `id` 命中 `idea` 的误加权；中文 key 仍可在更长文本中命中。
- session 新抽取事实从创建起默认 7 天 TTL，long_term 默认 NULL；接受候选保留候选期限；不追溯改写既有事实。
- 合并后继续使用 2000 字预算，整条保留来源与 revision。
- 候选近似冲突策略：同一精确作用域内与 ACTIVE 事实做词法 Jaccard（阈值 0.85），只在候选列表附加 `near_duplicate_of`/`near_duplicate_score` 与控制台提示；不自动合并、不自动晋升、不改写事实，显式 `supersedes` 不重复标记。该增量已进入 2026-11-29 的预览候选 06。
- 新增 `tests/test_memory_retrieval.py`（单元 + 独立 PostgreSQL）、`tests/memory_retrieval_preview_accept.py`（真实 Embedding/Qdrant）。

### PostgreSQL 连接复用

- `provider/task_ledger.py` 的 `_tx()` 改为有界空闲连接池：领取时校验、失效丢弃、idle 120 秒回收、池满关闭；事务语义、rollback 与异常传播不变；BEGIN 失败仅做一次无副作用重连。
- 独立 PostgreSQL 上单事务从约 35 ms 降至约 0.3 ms；数据库分组执行时间 47 s → 22 s。`tests/test_task_ledger.py` 新增连接复用、回滚复用、失效替换、BEGIN 重连与池上限用例。

### v47 修正版保留

上一候选 `v47-pool-preview-20261129-04` 的 Cube 删除等待明确 missing、只读 GET 观测、池责任转移代码保持不变，并随本候选一起部署复验。

## 已部署（仅预览）

- 前一预览候选 `v47-memory-pool-preview-20261129-05`：清单摘要 `sha256:e97237c68967f9350957e04d54411527e913f4552b0d3e3bce6ccc4738ec4ffe`，源码归档 SHA256 `90bdb1fbf1cd1d3e74749be31f0cbc31caaf4636aad93310dbd8527527e1c28a`。
- 候选 `v47-memory-pool-preview-20261129-06`：清单摘要 `sha256:b846375d610c8ec56678303db19dfd885080ac87c12e50397270bcf95cbebc06`，源码归档 SHA256 `25c15f789777c6b8966e1cb96783314cdf6beacc33953a3e02a56664b5162ab6`，包含近似冲突提示与 Memory 代际指针。
- 候选 `v47-memory-pool-preview-20261129-07`：清单摘要 `sha256:24e4cf889eee673e7ce096b39c52b0ae495cff7bf2d9be18783ef3e922bb1917`，源码归档 SHA256 `787cacf9074cb55123f8e5c825c41cb9984a2d4c19ab06595cc11b4744e068a9`，增加代际覆盖率门禁/追补/清理与 v44 中途 checkpoint。
- 候选 `v47-memory-pool-preview-20261129-08`：清单摘要 `sha256:f885878cb74053a0e267e9584bd946331d2f7932c3a0d6ee6fc1268110c09172`，源码归档 SHA256 `35d603f61def6b57ba60efc1e8f63713c5f120046282170056e4d408ede12af2`，增加从安全点人工续跑。
- 候选 `v47-memory-pool-preview-20261129-09`：清单摘要 `sha256:6fd8bc703ca81f0738633c738d01d68f8e4914fa367967e9cd5ea95b13d7857f`，源码归档 SHA256 `8c2d5fe466acc9c23189a27219c19475e367d9b8835d1d6d2189e372a7f912eb`，增加代码/浏览器工具人工审批。
- 候选 `v47-memory-pool-preview-20261129-10`：清单摘要 `sha256:fc7505e5c37a486aa20e980791b127706ed964af9b913432a87ccb6b3850d974`，源码归档 SHA256 `c34f52ad140e2409610caa2e2b1f761c6bdc8eed5c6525e44a1a2a8e9598d5af`，修复审批列表路由的查询串处理。
- 候选 `v47-memory-pool-preview-20261129-11`：清单摘要 `sha256:33e15861e449174cd612d0839def1bafb72f00669c9c9ab2a263c6ebce5a62c5`，源码归档 SHA256 `bca55c9aaf64a9a7dc77976a948bc691057be1b2453bdd40ea74fe6af6f04871`，增加代际 manifest 门禁与未知工具副作用核实。
- 候选 `v47-memory-pool-preview-20261129-12`：清单摘要 `sha256:e165f495805e04485fa7cef9b76b99a725dbe9a9836e2f801b17e471055af519`，源码归档 SHA256 `381ab1b86689670f36e3614ecca58441cb394cd77e351236d926de0bf39121d0`，包含镜像目录/治理 API、审批通知与自动续跑代码。
- 候选 `v47-memory-pool-preview-20261130-13`：清单摘要 `sha256:bee193be6b5986e5de8a22b2c200761259d0d8e45e4e890e5a9fca7a0a19b249`，源码归档 SHA256 `119d005d163ca287144fdf4bd6ff1085bf9c3d0c995eda8e8828df1d013d7166`，htpasswd 改为 bcrypt。
- 当前预览候选 `v47-memory-pool-preview-20261130-20`：清单摘要 `sha256:65f1ee5f72a46c00862eea27f115ac4c5e8c5027305bfd7214a0ff0522ae89cf`，源码归档 SHA256 `f154275504fb889d04556002d82205cceed1079ac8b24f87b8014526319c84b5`，Container 池 runner/API/worker 接线。
- 四节点（ebn0001/ebn0002/ebn0003/hci0001）均已导入 tag、digest 引用、config ID 引用并标记 `io.cri-containerd.image=managed`；预览 API/Worker/Reconciler 1/2/1 就绪。
- 切换按空队列门槛执行：关闭并排空池 → API 0 → 确认 → Worker/Reconciler 0 并等 Pod 消失 → 确认 → 更新 runtime agent 镜像与三个 Deployment → 恢复 1/2/1。
- 候选 05 切换前备份：`/root/agentone-backups/v47-pool-preview-20261129-04-claude/`（dump SHA256 `6749e2d01b6b6dbc7033f7bca374f804e6d1ef871b5c3286f8c23ce0cada8cab`）；候选 06 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-06-claude/`（dump SHA256 `ae6791bec24db131c5ee6b03595232c956a1b1ecb9f3d8b1d381390efd3e75f9`）；候选 07 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-07-claude/`（dump SHA256 `66e76e6ffa7e5fa25961d62bd2ca4a0b4afbaeff0ee1afba73fe68b5a591177c`）；候选 08 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-08-claude/`（dump SHA256 `f896901a543a613e1d940fd13cbdf29176266546fb2035192e859702552497b7`）；候选 09 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-09-claude/`（dump SHA256 `b5b52b6a714bb392630ef6244b4ec4f846236ed01e005f362ff910a588f6775c`）；候选 10 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-10-claude/`（dump SHA256 `fb3a8a80c7a54d5651faa50bc5ad9fde913aeae705fabc656a09b97e2e879b03`）；候选 11 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-11-claude/`（dump SHA256 `08c2030d5492a1f286efa8a18158f1cfa7f49424545fd44cf34c83fbbceda53b`）；候选 12 切换前备份：`/root/agentone-backups/v47-memory-pool-20261129-12-claude/`（dump SHA256 `cc44896468cf053284cad7f2ac6ad07c5b17a92041232164e138e2b4086944e8`）；候选 13 切换前备份：`/root/agentone-backups/v47-memory-pool-20261130-13-claude/`（dump SHA256 `be83eb9ebb2645ba273786579eb6c75c06793e4a7e00e4516369fc4ad95be362`）。13 的回退摘要为 `sha256:e165f495…`。
- 当前预览开关：`AGENTONE_CUBE_WARM_POOL_TARGET=0`，池无活动条目、无存活 guest。

## 已验收

### 测试

- local：177 passed / 91 skipped / 13 subtests。
- 独立 PostgreSQL（`agentone_index_test`）：185 passed / 12 subtests，含真实 pg8000 `text[]`/`ANY` 参数、NULL 精确作用域、TTL、连接池、近似冲突只读性、代际指针切换、manifest 漂移门禁、中途 checkpoint、续跑门禁、工具审批与未知副作用核实。
- 跳过项不计为数据库通过。

### 真实预览

- **两轨检索**：session 候选 7 天 TTL、接受后保留 TTL、真实向量点按 revision 命中、session 语义命中、长期项词法+语义+精确 key、应用精确隔离、过期隐藏并删除向量、Embedding 故障词法降级、2000 字预算、探针向量清理，全部通过。
- **双 owner 并发**：一项命中、一项冷回落；第三轮命中新实例；三个 ref 不同，私有标记未串用，均 SUCCEEDED/RELEASED；命中终态约 1740.9/1099.4 ms，冷回落 2420.3 ms。
- **控制器重启**：空闲 guest 经账本恢复为 RELEASED、条目 RETIRED，只读 GET 确认实际 missing。
- **关闭与排空**：活动池条目归零、实际 guest 归零。

### v46 同候选真实浏览器旅程

使用节点私有 fixture，经 SSH 转发 `127.0.0.1:32191 → ebn0003:30091`，Chrome/Playwright 390px：

- 托管页真实模型流式：真实回复包含 1–100，SSE 建流 2 次（含重连），重连携带非零 `Last-Event-ID`，终态前可见部分回复，跨会话 404，浏览器错误 0。
- 跨站 Widget：同上，并验证关闭功能后聊天仍可用、活动流被撤销。
- 上传：托管页与 Widget 均为二进制逐字节一致、同内容重试版本不变、同名不同内容 409、浏览器错误 0。
- 本地拦截 API 的体验 UI 与 Memory 提案 UI 回归通过（390px）。
- 顺序注意：Widget 功能关闭用例会把 `uploads` 置假，上传用例前需重新运行 fixture 刷新脚本。

### 同版本冷/热 30 轮（见 [证据](../../evidence/performance/2026-11-29/README.md)）

| 组合 | 中位数 | 样本 P95 |
| --- | --- | --- |
| Cube 冷 | 2092.75 ms | 2604.72 ms |
| Cube 热（27/30 命中） | 1109.15 ms | 2094.09 ms |
| Container 冷 | 2102.40 ms | 2253.25 ms |

池命中时创建段中位数 30.7 ms，`runtime_create_started → workspace_ready` 615.8 ms，达到“启动段 1 秒内”的目标；完整轮次仍含排队与 0.5 秒客户端轮询。上一摘要对照：Cube 冷 3233.67 ms、热命中 3185.10 ms、Container 冷 3265.70 ms。改善同时来自连接复用与预热池，不能全部归因于池。

## 未完成与边界

- Container 预热池未实现。本轮 Container 只获得共享的连接复用与轮询优化（3.27 s → 2.10 s）；通用引导/领取协议与最小权限仍未设计，不能用复用客户 Pod 代替。
- 两轨检索的迁移版本账本未做；向量代际增量已随候选 06/07 部署：影子重建、覆盖率门禁与追补、PG 指针原子切换与回退均现场验证；查询期强制代际过滤、旧代清理策略与在途索引作业对账仍待完成。
- v44 durable checkpoint/工具副作用契约、v45 业务仓库 ACL/签名、v46 全旅程回归、AgentKit 全量对标与发布门禁仍按交接顺序待做。
- 正式环境、正式发布与正式数据未改动。

## 合成资源与清理

- 性能 owner 的 `perf-*` 智能体、服务、会话已按规则关闭、下线并逻辑删除；性能脚本每次运行的资源 ID 保留在节点私有原始数据中。
- 检索探针 owner 保留为审计与逻辑墓碑，探针向量已删除。
- 独立测试 Pod `agentone-pool-pg-test-20261129` 与旧 `agentone-index-pg-test-20261129` 仍在，前者 2/2，后者 1/2 NotReady；清理会丢失其 emptyDir 测试库，待证据归档后再决定。

## v43 向量代际首个增量（候选 06 已部署并验收）

- `tests/memory_generation_migrate.py` 支持 `build/verify/activate/status/delete`；影子集合与在线索引使用相同 point ID 与 payload。
- 真实预览数据 15 条 ACTIVE 重建到 `mem_bge_m3_1024_v1_g20261129`：覆盖率 15/15，缺失/漂移/多余 0；切换后两轨检索与索引验收通过，回退后旧集合仍 15/15。
- 发现配置重启切换在滚动更新期间会造成新旧 Pod 混读；新增 PostgreSQL `memory_generations` 指针，`active_collection()` 统一索引写入、Mem0 适配器、语义检索与审计；`activate_generation()` 单事务切换，部分唯一索引保证只有一个 ACTIVE。该指针已随候选 06 部署：运行中的 API/Worker 通过 PG 指针在单事务切换后立即读取影子集合，检索与索引验收通过；回退指针后旧集合仍 15/15。
- 预览库已附加 `memory_generations`（当前配置集合 ACTIVE），影子集合保留；不影响旧代码。

## v43 覆盖率门禁、追补与清理（候选 07）

- `record_coverage` 记录验证快照；`activate_generation` 未强行指定时必须满足：已记录覆盖、`found == expected`、快照在 5 分钟内，且当前 ACTIVE 行数仍等于验证时行数。
- `catch_up` 只重写缺失/漂移行；`purge` 仅删除 SHADOW/RETIRED 集合并要求重复集合名确认，PG 行标记 DELETED。
- 真实预览演练：验证影子 15/15 后新增一条 ACTIVE 记忆，激活被拒（`16 now, 15 verified`）；`catch_up` 修复 1 条后 16/16，无强制激活成功；运行中检索验收通过；回退指针后原集合验证 15/15。

## v44 durable Loop 状态（候选 07）

- 新增 `POST /api/runtime/checkpoint`：仅工作负载凭据、仅活动 turn，写入 `agent_turns.checkpoint/checkpoint_seq/checkpoint_safe` 和 `loop_checkpoint` 事件；序号单调，迟到/重放请求不能回退；内容限 32 KiB。
- configured 标准 Loop 在模型回复后（有工具调用则 `safe=false`）和工具结果应用后（`safe=true`）写检查点，保留最近消息与轮次。
- 真实会话：configured turn SUCCEEDED，`checkpoint_seq=1`、`checkpoint_safe=true`、存在 `{"seq":1,"safe":true}` 事件。
- 运行中强制删除 guest：turn FAILED（runtime disappeared）、`checkpoint_seq=0`、0 个检查点，说明未到达安全点时不盲重派；账本 FAILED/RELEASED，运行时无残留。
- 未实现：从安全点自动/人工续跑、工具副作用未知的核实流程、人工审批。当前策略仍是“无安全点则保守失败”。

## v44 安全点人工续跑（候选 08）

- 新增 `POST /api/turns/{id}/resume` 与 `ProductStore.resume_turn`：仅 FAILED/CANCELLED、`checkpoint_safe=true`、旧作业终态且运行时 RELEASED、子工具作业无未决效应时，才在同一会话创建新轮次；新轮次保存 `resume_of` 与 `resume_checkpoint`。
- 上下文接口返回 `resume_checkpoint`；configured 标准 Loop 以检查点消息与轮次继续，不再重复追加历史输入。控制台失败轮次显示“从安全点续跑”。
- 终止轮次写入时不再用 NULL 覆盖已有 checkpoint（`CASE WHEN NULL THEN 保留`），避免运行中丢失安全点。
- 真实现场：配置式智能体先执行 `code_run`（sleep 2s），安全点 seq=2/safe=true 落库后强杀 guest；旧轮次 FAILED、CHECKPOINT 保留；`resume` 返回 201，新轮次 SUCCEEDED、答案 3907 字符、`resume_of` 指向旧轮次；旧 job 的 code_tool=1、新 job 的 code_tool=0，工具未被重复执行；新 job SUCCEEDED/RELEASED。
- 未实现：自动续跑（当前需 owner 触发）、工具调用前人工审批、未知工具副作用的核实入口。

## v44 工具调用人工审批（候选 09）

- 能力绑定新增 `approval.tools.code|browser`；开启后，工具请求先写 `tool_approvals` 并由 guest 请求阻塞等待 owner 决策（最长 220 秒/240 秒超时），批准才入队，拒绝/过期返回 403，不入队。
- 审批按 (turn, kind, payload) 幂等；owner 只能决定自己的审批；10 分钟未决自动 EXPIRED；批准/拒绝写审计。
- `GET /api/approvals?state=...` 与控制台会话页“待审批工具调用”卡片；批准/拒绝按钮。
- 真实现场：批准用例中 code_tool 作业 SUCCEEDED/RELEASED、turn SUCCEEDED；拒绝用例审批 REJECTED、该 turn 下 code_tool 作业数 0、turn 仍可由模型收尾。审批人记录为 owner。
- 未实现：自动续跑、未知工具副作用的核实入口、审批通知/超时策略配置。

## v43 manifest 漂移门禁与 v44 未知副作用核实（候选 11）

- `record_coverage` 现在同时记录 ACTIVE 集合的 manifest（target/id/revision/content_sha256 的哈希）；`activate_generation` 额外要求当前 manifest 与验证时一致，关闭“验证后仅更新既有行（数量不变）”的窗口。
- 真实现场：影子 16/16 验证后把同一探针项从 rev2 更新到 rev3，激活被拒（`memory rows changed since verification`）；`catch_up` 后 16/16 无强制切换成功；回退原集合后删除探针，15/15。
- v44 新增 `GET /api/turns/{id}/tool-effects` 与 `POST .../tool-effects/{job}/resolve`：子工具 effect 为 UNKNOWN 时续跑被拒；owner 以 applied/not_applied 核实后写审计并解锁。
- 真实现场：注入 UNKNOWN 子工具 effect 后 resume 返回 409 `a child tool has unresolved effects`；核实 `NOT_APPLIED` 返回 200；再次 resume 返回 201，新轮 SUCCEEDED。

## v44 自动安全点续跑（工作区，未部署）

- 新增 `agentone/auto_resume.py` 与 `AgentOne` 维护线程：仅选择 FAILED、`checkpoint_safe`、有检查点、会话无活动轮次、无既有续跑、子工具终态且无 UNKNOWN effect、24 小时内失败的轮次。
- 每个源轮次最多续跑一次（`agent_turns(resume_of)` 部分唯一索引）；自动续跑复用统一入队函数 `agentone/turn_queue.py`，与 API 手动提交同一份 payload/执行/用量/审计逻辑。
- 开关 `AGENTONE_AUTO_RESUME_SAFE_CHECKPOINTS` 默认关闭；`AGENTONE_AUTO_RESUME_MAX_AGE_SECONDS` 默认 86400。
- 测试：开关关闭不动作；开启后创建一个续跑轮次并排队；第二轮因活动轮次/已续跑而不重复。local 180、PG 195。
