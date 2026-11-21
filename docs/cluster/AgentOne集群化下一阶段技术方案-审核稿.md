# Agent One 集群化下一阶段技术方案（审核稿）

日期：2026-11-20
状态：**待用户审核，未实施**。基础设施（K8s / Ceph / CubeSandbox）已完成并验收，
不等于 Agent One 平台已完成集群化；本文只讨论平台侧的改造设计。

## 0. 结论先行

- 现有 Provider 的四个单机假设——SQLite、本地文件锁、Docker socket、本机 VM broker——
  任何一个保留，多副本都会出现重复执行、任务丢失或恢复误删。
- 建议按 **数据与任务层 → 运行时适配 → VPC/多租户** 三段推进，每段有独立退出条件。
- 首期目标不是"高可用"，而是"可重调度 + 不重复执行 + 不误删"。数据库、网关等
  单实例组件明确标注单点，不宣传无中断。

## 1. 现状阻碍

| 单机假设 | 位置（现有实现） | 集群化后果 |
| --- | --- | --- |
| SQLite 单文件 | Provider 状态、任务、会话记录 | 多副本各写各的，数据分裂；无法跨节点读取 |
| 本地文件锁 | 创建/删除互斥 | 跨节点互斥失效，同一 Agent 被并发创建或双删 |
| Docker socket | Container 运行时 | 只能操作本机容器；节点故障无法迁移 |
| 本机 VM broker | VM 运行时 | VM 生命周期绑死单节点，调度器无法感知 |
| 进程内任务队列 | 任务 claim | 副本 A 领取后崩溃，副本 B 无法接管；无 fencing 会重复写 |

## 2. 目标架构

```
Ingress (443, alpha/cube 域)
   │
   ├─ agentone-api        stateless ×2+   只读写 DB/对象存储，不碰运行时
   ├─ agentone-scheduler  leader-elected  只做排队/租约/回收
   ├─ agentone-worker     ×N              任务执行 + 运行时适配
   │     ├─ container adapter  → Kubernetes API (Pod/Job)
   │     ├─ cube adapter       → CubeMaster/CubeAPI
   │     └─ vm adapter         → KubeVirt API（后续）
   ├─ PostgreSQL (RBD)      任务、租约、账本、用户/Agent 元数据
   ├─ Redis                 队列、短期锁、心跳缓存
   ├─ RGW S3                制品、包、对象
   └─ CephFS (RWX)          跨节点共享工作目录（仅确需共享时）
```

### 2.1 数据层

- **PostgreSQL**：平台元数据与任务账本。首期单主（RBD RWO 卷，`Retain`），
  节点故障靠重新调度 Pod + 挂回卷恢复；HA（Patroni/CNPG）放到后续阶段，不在本期承诺。
- **Redis**：只做可重建缓存（限流、会话、热数据），**不承载任务队列**；任务领取一律走
  PostgreSQL 任务表。
- **对象存储**：RGW 的 `cube-artifacts`（运行时制品）与平台专用 bucket 分开身份、分开池配额。
- **用户文件**：单写场景用 RBD 卷（每个 Agent/会话一个 PVC）；确需多节点共享时用
  CephFS RWX。禁止把用户数据写到宿主本地盘。

### 2.2 任务模型（核心改造）

- 任务表字段：`id, state, owner, lease_until, fence_token, attempts, runtime_ref, idempotency_key`。
- 领取：`UPDATE ... SET state='claimed', owner=$w, lease_until=now()+ttl, fence_token=fence_token+1
  WHERE id = (SELECT id FROM jobs WHERE state='queued' ... FOR UPDATE SKIP LOCKED) RETURNING *`。
- 心跳续租；**fencing 的边界必须先说清**：`fence_token` 只能拒绝旧 Worker 对账本的
  迟到写入，**不能**阻止旧 Worker 启动的运行时继续运行，也**不能**撤销已经发出的外部调用。
  因此“租约过期”不等于“可以重跑”。
- 租约过期后任务进入 **RECOVERING**，先核查再决定，不允许直接回到 QUEUED：
  1. 按账本里的 `runtime_ref` 查询真实运行时（Pod / Cube sandbox / VM）是否存在；
  2. 运行时已不存在 → 记录本次尝试失败，允许重新入队；
  3. 运行时仍存活 → 取得控制权（接管）或确认终止成功后，才允许重试；
  4. 结果不明（如创建请求已发出、Worker 在记录 `runtime_ref` 前崩溃）→ 保持 RECOVERING，
     先查询运行时再决定，禁止盲目重发创建。
- 只有写入 `recovery_resolution`（adopt / terminate-then-requeue / fail）后，任务才能离开
  RECOVERING。每次领取递增 `fence_token`，旧 Worker 的迟到写入被拒绝。
- 外部副作用（创建、删除、发布、S3 写入、MCP 调用）一律携带幂等键；**fencing 不替代幂等**。
- 公网/平台侧操作全部携带幂等键；创建类操作先查账本再调运行时，运行时不支持幂等时
  以账本 + 对账兜底。
- **对账器（reconciler）**：周期性比对 DB 账本与真实运行时清单
  （Pod / Cube sandbox / KubeVirt VM），处理三类偏差：账本有运行时无、运行时无账本有、
  双方都在但状态不一致。删除必须走"标记删除 → 确认运行时消失 → 落账"，不做先删记录。

### 2.3 API / Worker 拆分

- API 进程禁止：SQLite、本地锁、Docker socket、任何宿主命令、任何运行时 SDK 直连。
- Worker 进程独占运行时适配层；同一任务只允许一个持有有效租约的 Worker 操作。
- 迁移顺序：先替换存储与锁（P1），再切运行时（P2/P3）；两件事不要同时做，
  否则故障无法归因。

## 3. 三类运行时适配

### 3.1 Container

- 以 Pod / Job 替代 Docker socket：非 root、只读根文件系统、禁止 hostPath 与
  `privileged`（Cube 自身组件除外）。默认容器运行时就是 runc，`runtimeClassName`
  **仅在集群确实存在该 RuntimeClass 时才显式设置**（当前 `kubectl get runtimeclass`
  为空，因此首期省略该字段）；不得写死不存在的 RuntimeClass 名称。
- 网络：默认走 Pod 网络与 NetworkPolicy；需要 VPC 时加 Multus 第二网卡。
- 资源：每实例 requests/limits 显式声明，禁止只设 limits。

### 3.2 microVM（CubeSandbox，已有）

- 复用现有 `cube-system`：adapter 走 CubeMaster/CubeAPI，不直接调用 cubelet。
- 制品走 S3（`cube-artifacts`）；**Cube 的本地 WAL/缓存允许存在于 `/data/cubelet`**，
  属于可重建的临时数据，持久后端在 Ceph（RBD/CephFS/S3），不要把本地盘当作持久层。
- 资源上限继续受 CubeMaster 严格小于阈值约束（当前 2001m 允许 2 核）。
- 每个 sandbox 的节点归属由 `cube.tencent.com/cube-node` 与预算共同决定；
  跨节点恢复已于 **2026-11-20** 验收通过。

### 3.3 VM（KubeVirt + CDI，评估项，本期不部署）

- 版本：选与 K8s 1.32 兼容的 KubeVirt 1.5/1.6 系列，CDI 1.6x；**上线前必须核对
  1.32 兼容矩阵与 CULinux 5.10 内核**，不直接套用上游 master。
- 前提：节点已有 `/dev/kvm`；`virt-handler` 为 DaemonSet；VM 镜像经 CDI DataVolume
  从 S3/镜像仓库导入；系统盘用 RBD RWO。
- 预算（建议）：每 VM 2 vCPU/4GiB 起；每节点首期 ≤4 台；不开启 PVM 宿主内核。
- 与 Cube 共存：两者都吃 KVM 与内存，必须显式分配配额，禁止无上限并发。
- 未部署、未验证，本文不将其计入可用能力。

## 4. 持久化边界

| 数据 | 介质 | 说明 |
| --- | --- | --- |
| 平台元数据/任务账本 | PostgreSQL on RBD | 单主，`Retain`，不自动删除 |
| 用户单写文件/VM 系统盘 | RBD | 每用户/实例独立 PVC |
| 跨节点共享目录 | CephFS RWX | 仅确需共享时使用 |
| 制品/包/对象 | RGW S3 | 平台与 Cube 分 bucket、分身份 |
| 运行时临时盘 | CubeS3lvol / emptyDir / `/data/cubelet` 本地 WAL 与缓存 | 明确可丢弃、可重建；不当作持久层 |

备份：当前**没有外部备份目标**，只能算集群内副本与快照；文档必须标注"灾备未完成"。

## 5. 网络与用户 VPC

- 管理 `bond_mgmt`（172.16.3.0/24）、存储 VLAN160（10.34.3.0/24）、业务 `bond_virt` trunk。
- VPC 池：VLAN 200–4000，一 VPC 一 VLAN；地址池 10.64.0.0/12，初期每 VPC 独占 /24，
  网关 .1，工作负载 .10–.250。
- 三类运行时接入方式：
  - Container：Multus + bridge/VLAN（或 OVS），默认 Pod CNI 保留管理通信；
  - microVM：Cube provider 网络按实例绑定 VLAN —— **当前版本是否支持尚未验证**，
    这是 P5 的退出条件之一，不能用 hostNetwork 冒充 VPC；
  - VM：Multus + bridge 接入同一 VLAN。
- 隔离：VPC 流量不得到达管理网、存储网、控制面；网关独立 netns，禁止在每台宿主
  配 .1 网关。
- 验收：两个 VPC 互不可达、同 VPC 跨节点可达、管理/存储不可达、删除后 VLAN 可安全复用。

## 6. 资源预算（现状基线）

**CPU 口径**：每台机器 20 个物理核 / 40 个逻辑线程。Kubernetes 的 capacity 按 40 计，
但 CPU 密集型负载必须按 20 物理核定容，不能把超线程当独立核使用。

**已扣除的部分（不要重复扣）**：kubelet `systemReserved = 16 CPU / 84GiB`，已包含
OS/K8s、Ceph 主机侧预留和 **Cube guest 的 6 CPU/48GiB**。这部分已经体现在
Allocatable 中，**不得再从 Allocatable 里扣一次 Cube guest 预留**。

| 节点 | 物理/线程 | 内存 | Allocatable（已扣 16C/84GiB） |
| --- | --- | --- | --- |
| ebn0001 | 20C/40T | 250GiB | 24 CPU / 165GiB |
| ebn0002 | 20C/40T | 187GiB | 24 CPU / 102GiB |
| ebn0003 | 20C/40T | 219GiB | 24 CPU / 134GiB |
| hci0001 | 20C/40T | 219GiB | 24 CPU / 134GiB |

**Allocatable 之内实际占用**（这些才是要从 24 CPU / 剩余内存里再扣的）：

| 项 | CPU | 内存 | 说明 |
| --- | --- | --- | --- |
| Cube 运行时 Pod requests（每节点） | 2.65 | 20.2GiB | cubelet 500m/1Gi + egress 100m/128Mi + egress-net 50m/64Mi + **s3lvol 2C/19Gi** |
| Cube guest 预留 | 6 | 48GiB | 已在 systemReserved，**不重复扣** |
| Ceph 主机侧 | — | — | 已在 systemReserved，**不重复扣** |
| 平台 API/Worker | 4 | 16GiB | 集群级，不是每节点叠加 |
| 平台 PostgreSQL | 4 | 16GiB | 单实例，只落一个节点 |

按此计算，ebn0002 是内存最紧的节点：Allocatable 102GiB，扣 Cube 20.2GiB 后约 82GiB，
再放平台 16GiB + DB 16GiB 仍有余量，但**不得再叠加内存型负载**；s3lvol 的 19GiB 是
每节点固定成本，做容量规划时必须先扣掉。

## 7. 实施阶段与退出条件

| 阶段 | 内容 | 退出条件 |
| --- | --- | --- |
| P1 | PostgreSQL + 租约/fencing + 恢复状态机；替换 SQLite/本地锁 | ①旧 Worker 恢复后的迟到写入被拒绝；②创建请求结果不明时先观测运行时，禁止盲目重发；③租约过期但运行时仍存活时不得重新排队；另加双 Worker 原子领取、不重复执行 |
| P2 | API/Worker 拆分 + Container 适配（K8s Pod） | 容器类任务跨节点创建/执行/销毁；节点故障后重调度成功 |
| P3 | Cube adapter 接入（已有集群） | 跨节点创建、暂停/恢复、销毁；账本与运行时清单一致 |
| P4 | KubeVirt + CDI 评估/PoC（单独审批） | 兼容矩阵确认；VM 启停、RBD 系统盘读写、与 Cube 共存不超预算 |
| P5 | VPC/VLAN 与三运行时接入 | 第 5 节验收项全部通过；Cube 的 VLAN 绑定能力有明确结论 |
| P6 | 平台 HA 与灾备 | 外部备份目标确定；DB 故障切换方案与演练通过 |

每阶段未通过不进入下一阶段；基础设施变更与本表分开评审。

## 8. 风险与未决项

1. **Cube 是否支持按实例绑定 VPC/VLAN 未验证**，直接影响三运行时 VPC 隔离能否成立。
2. PostgreSQL 首期单点；RBD RWO 在节点故障后的重挂载需要实测（CSI 已具备拓扑支持）。
3. Ceph `size=2/min_size=2`：单节点故障时降级 PG 会停止 I/O，属用户已接受语义。
4. KubeVirt 与 CULinux 5.10、Cube 同机共存的内存/KVM 竞争需要压测。
5. 没有外部备份，灾备未完成。
6. `cube.tencent.com/compute` 污点未启用（chart 内置 MySQL/Redis 无 tolerations），
   当前节点隔离不完整；启用需先改 chart。

## 9. 已确认决策（2026-11-20）

| 决策 | 结论 |
| --- | --- |
| 数据库 | PostgreSQL，平台独立实例与独立身份；**首期直接用数据库任务表领取任务**；Redis 只做可重建缓存，不做队列 |
| VM | 保留本期目标；P3 完成后做 KubeVirt PoC，再进入三运行时 VPC 验收 |
| VPC | 首期限定 **L2 同 VPC 跨节点互通与隔离**；L3 网关、NAT、外部访问后续阶段 |
| compute 污点 | 先不启用；四台融合节点都加污点收益有限，改用明确调度约束、资源配额和权限控制 |
| 外部备份 | 目标尚未提供；P1 可实施，但必须保留"灾备未完成"，上线前落实外部备份与恢复演练 |

仍需在 P4/P5 前确认：KubeVirt 与 CULinux 5.10 的兼容版本、Cube 按实例绑定 VLAN 的能力。
