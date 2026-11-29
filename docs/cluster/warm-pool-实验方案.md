# Cube warm pool 实验方案（隔离预览）

日期：2026-11-22
历史状态（2026-11-22）：调研/方案。当前 v47 实现与现场验收见文末。

## 1. 现有机制核验

Cube 0.7.3 chart 提供：

- lifecycle-manager 的 auto-pause / auto-resume 与 warm replicas；这是控制面高可用，不是 guest 预热池。
- cube-proxy 与 lifecycle-manager 协作的 pause/resume 回调；可用于恢复已暂停 sandbox。
- `dataSnapshotPack`、snapshot 相关 hostPath 和 template center 配置；可复用为模板/快照来源，但当前 chart 未提供“固定模板 guest 池”的原子领取 API。
- 因此不能把 lifecycle-manager 的 warm replica 当成 Agent 预热实例；需要平台侧池管理器，复用 Cube template/snapshot，不另造调度器。

## 2. 池契约（建议）

- 固定模板 + 固定入口；池实例不含用户凭据、私有文件、Memory。
- 原子领取：DB 行锁/唯一 token；容量上限、补池、TTL、节点故障、未知创建结果对账、回收、关闭开关。
- 领取后才绑定 workload token/session；使用后默认销毁；资源计入现有 Cube guest 预算。
- 不改变 v32 的 runtime 路径；预览入口独立 Feature Flag/namespace。

## 3. 基线后再比较

先完成 Cube create → first command → Agent/Workspace ready → first response → full execution 的分段测量，再比较 warm pool 的端到端用户延迟；不能用 SDK create 返回速度代替用户延迟。

## 4. 当前状态

- 机制核验：完成（chart 文档/values 检查）。
- 池管理器/预热实例：**未实现**。
- 实验：**未开始**；需先锁定 Cube 版本、模板、资源预算和 v32 性能基线。

## 2026-11-29 v47 续做约束

本轮用户授权将 Container 和 microVM 启动性能纳入 v47。现场只读核实 Cube 控制面镜像为 v0.7.3，SDK 依赖仍按当前平台 Containerfile。上文 2026-11-22 的状态保留为历史，当前池管理器仍待实现。

先在固定候选上测量现有节点缓存下的新实例。记录 claim、runtime_create_started、runtime_created、guest_first_contact、workspace_ready、首个模型增量和 finished。guest_first_contact 表示 Python 引导程序第一次联系平台的观测点，不能当成虚拟机内核启动时间。无模型 BYO 用于定位运行时链路，真实模型轮次用于核验用户首分片延迟。

池设计需处理当前实现的以下约束。

- CubeRuntime 的数据环境当前由 create 写入适配器内存。领取池实例后，需要在原子资源绑定完成后注入新任务环境。
- Container Pod 的启动命令与环境当前固定在创建请求中。预热 Pod 需要独立通用引导/exec 契约，不能把含上一用户环境的 Pod 再次入池。
- 池实例使用平台技术身份、固定模板/镜像摘要和受限网络，不携带客户 token、文件、Memory 或业务身份。每个实例最多交付一次，使用后走现有释放路径。
- 领取需在同一 PG 事务中确认任务 fence、池持有者 lease 和唯一 runtime_ref，把释放责任从池记录转到实际任务。需保留明确转移事件，验证旧池持有者无法再删除它。
- 当前孤儿扫描根据运行时原 job 标签查账本。若标签仍指向池任务，必须先按事务内确定的当前资源持有者检查，防止扫描器误删已交付的实例。
- 创建结果未知时继续执行既有发现/观测协议。池容量不足、模板不匹配或没有安全领取证明时走冷创建。关闭池开关后停止补池，并对未领取资源确认回收。
- 首轮实验分别记录资源空闲成本、命中率、领取失败率、冷路径回落、并发争抢、故障与隔离。优化选择由分段基线决定，性能结论以同一工作负载复测为依据。

### v47 首个 microVM 池实现

首轮预览目标容量为 1，配置上限为 2，READY TTL 默认为 120 秒。池资源使用独立技术账本任务和 agentone.pool_job metadata，普通任务保持 agentone.job。新版本发现与恢复同时识别两类身份，旧环境扫描器不会把池实例误认为其他账本中的未知客户任务。

池控制器在同一事务中入队并指定领取技术任务，普通 Worker 看不到无主 QUEUED 窗口。READY guest 领取时，确认实际任务 fence 和技术任务 lease，原子记录 runtime_ref 及释放责任转移。原技术任务标为 TRANSFERRED，实际任务承担后续释放；孤儿扫描先检查当前活动持有者。guest 仅交付一次，领取后才绑定客户短期凭据。

池键包含模板 ID、任务时限、网络配置和模板来源指纹。控制器在创建前、就绪后复核 Template 元数据来源指纹，变化时回收该 guest。现场模板为 tpl-7b9d9fccb83c4b9b8e070f92，SDK 返回 version=v2、状态 PARTIALLY_READY、instance_type=cubebox。来源指纹为 67147c51b4394417b5a8dd60a8bc9bf88d906f8c48f2adbf562d668efe42859e。cpu_count/memory_mb 返回 0，不能据此报告实际 guest 资源为 0。

创建结果未知时停止续租并保留恢复责任，沿用原账本的发现与观测路径。未开始创建的预留任务若被恢复重排，普通 Worker 会将其作为控制任务关闭，避免按客户命令执行。关闭实验后，未领取实例经账本释放路径回收；切换到旧镜像前先关闭池并确认技术任务、释放责任及实际 guest 已清理。

当前实现与独立数据库验证仍在推进，尚未启用现场预热池。Container 首轮采用空闲领取和完成检测优化，新增 pods/exec 权限尚未纳入本轮实现。

### 模板指纹修正

现场对比普通 microVM 创建前后的模板响应，唯一变化路径为 create_request.requestID。该字段在 Sandbox 创建时变化，已从指纹输入剔除；模板 ID、version、build job、镜像信息、资源和创建配置仍参与指纹。新增回归验证请求 ID 变化不改变代际，而快照来源变化必须改变代际。上文 67147c... 是包含请求 ID 的初次诊断值，不能用作启用配置；启用前使用修正后的现场指纹。

### 2026-11-29 v47 预览单次使用验收

当前候选为 v47-pool-preview-20261129-02，四节点摘要 sha256:77ba3ecd63fd51be90bc7331baa86751841f1e08301846bd543fb2c3804b9623。源码归档 SHA256 为 951c5e1cfdfcdd0909dbfd6918379914e851141cdc0afc1851fde817f11864a2。修正后的模板指纹为 29c0811fbd79cedc246bccd23cde0b66c288eb298adbec53c7c74a0ae01d0689，普通冷创建前后保持一致。该值是模板元数据来源指纹，不能当作 OCI 镜像摘要。

预览容量 1，TTL 120 秒。真实双租户并发中一项命中、一项冷回落，随后串行请求命中新的池实例。三个 runtime_ref 均不同，guest 私有标记未串用，三个作业均 SUCCEEDED 且 RELEASED。端到端观测分别约 3287、5375、2831ms，样本仅用于隔离和路径验收。脚本为 tests/warm_pool_preview_accept.py，原始结果在 ebn0003 的 /root/agentone-build-v47-pool-20261129-02/accept.json。

独立空数据 PostgreSQL 回归通过 126 项及 12 个子测试。预览升级前的备份保存在 /root/agentone-backups/v47-pool-preview-20261129-02，已完整恢复到独立 agentone_pool02_restore_test。正式仍为 2026-11-28 发布版本。30 轮性能、控制器重启与关闭回收继续验收，尚不据此宣布 v47 完成。

### 交接时最终候选与待验（2026-11-29）

预览已切换 v47-pool-preview-20261129-04，清单摘要 sha256:e92824b49ed5333de4ec98904069ea210d095d0a199936f28d3ddb31918fcfa4，API/Worker/Reconciler 1/2/1 均就绪，池 target=0。该候选补充 Cube 删除后明确 missing 才完成释放，以及只读 GET 状态观测；warm02 的真实重启/关闭回收通过，但最终修正仍需真实复验。warm02 的 30 轮全部成功且命中，中位数 3158.55ms、样本 P95 3288.93ms，同一最终摘要的冷/热成对30轮尚未完成。正式保持原发布版本。完整现场、测试状态、未部署代码与下一步见 [Claude 开发接手记录](Claude-开发接手-2026-11-29.md)。

### 2026-11-29 Claude：最终修正版与同版本冷/热验收

候选 `v47-memory-pool-preview-20261129-05`，清单摘要 `sha256:e97237c68967f9350957e04d54411527e913f4552b0d3e3bce6ccc4738ec4ffe`，源码归档 SHA256 `90bdb1fbf1cd1d3e74749be31f0cbc31caaf4636aad93310dbd8527527e1c28a`。该候选在上一修正版（删除等待明确 missing、只读 GET 观测）基础上加入 PostgreSQL 连接复用和两轨 Memory 检索；池机制未改。

现场复验：双 owner 并发一项命中、一项冷回落，第三轮命中新实例，三个 ref 不同、私有标记未串用、均 SUCCEEDED/RELEASED；控制器重启后空闲 guest 经账本 RELEASED、条目 RETIRED、只读 GET 确认 missing；关闭容量后活动条目与实际 guest 均归零。

同版本 30 轮：Cube 冷中位数 2092.75 ms、样本 P95 2604.72 ms；Cube 热 27/30 命中，中位数 1109.15 ms、P95 2094.09 ms，命中时创建段 30.7 ms，`runtime_create_started → workspace_ready` 615.8 ms。Container 冷 30 轮中位数 2102.40 ms。上一摘要对照为 Cube 冷 3233.67 ms、热命中 3185.10 ms、Container 冷 3265.70 ms；改善同时来自连接复用与预热池。原始数据在 ebn0003 `/root/agentone-build-v47-memory-pool-20261129-05-{cold,warm,container}/`，脱敏汇总见 [证据](../../evidence/performance/2026-11-29/README.md)。

池命中率在背靠背流量下受单容量补池周期限制（27/30）；完整轮次仍包含排队与 0.5 秒客户端轮询，不能把 615.8 ms 启动段直接当成端到端承诺。Container 通用预热协议仍未实现。完整结论与未完成项见 [v47 验收](Claude-v47-memory-pool-验收-2026-11-29.md)。

### 腾讯 CubeSandbox 60ms 口径与本站实测（2026-11-29）

腾讯 CubeSandbox 官方资料宣称冷启动低于 60ms（单并发约 41ms，50 并发平均 67–92ms），并明确其手段是“预快照池化 + CubeCoW 写时复制 + EPT 惰性加载”，即用快照恢复替代完整 Guest OS 启动；另有快照/克隆/回滚与自动暂停恢复。该指标是 CubeBench 在裸金属上测得的**沙箱创建/恢复**时延，不包含 Agent 引导、Python 启动、平台 HTTP、工作区准备或模型循环。[官方简介](https://docs.cubesandbox.com/zh/guide/introduction)、[开源仓库](https://github.com/TencentCloud/CubeSandbox)、[腾讯云发布稿](https://www.tencentcloud.com/dynamic/news-details/101123)、[QCon 议题](https://qcon.infoq.cn/2026/shanghai/presentation/7393)。

本站不是同一口径，也不应直接对比：

- 现有 READY guest 池的沙箱获取段（`runtime_create_started → runtime_created`）中位数 **30.7ms**，已经是“直接交付已启动实例”，优于 60ms 的沙箱创建口径；
- 池命中后的 `runtime_create_started → workspace_ready` 为 **615.8ms**，主要耗时是 Cube 执行通道 + Guest Python 引导 + 经 NodePort/代理的首个平台请求，不是 microVM 启动；
- 因此“60ms”不能作为 Agent 启动承诺，本站也不宣称达到该数字。

快照池可行性实测（本集群 Cube 控制面 0.7.3 / SDK 0.8.0，预览 API Pod 内）：

| 操作 | 结果 |
| --- | --- |
| 新建模板 guest | 682.9ms |
| guest 首条命令 | 638.7ms（后续同类命令约 30–140ms） |
| `fork(1)` | HTTP 404，当前控制面不支持 |
| `create_snapshot`（full） | 24838ms，不适合按次领取 |
| `clone(1)` | 失败：源 sandbox 不在 running 状态 |
| 探针清理 | 已删除探针 guest 与自建快照；保留复测前已存在的 `snap-717a…`，未触碰 |

结论：预快照池化在腾讯的 CubeCoW/本地存储优化下成立，但本站当前控制面与存储不支持可用快照路径；继续使用“常驻 READY guest、领取即转移、用后销毁”的池更简单且沙箱获取更快。若要接近 60ms 的**端到端**体验，需要 Guest 内常驻 runner、近端数据通道和工作区预置，这属于新一轮设计，不能靠开启快照开关获得。
