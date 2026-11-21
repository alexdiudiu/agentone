# Agent One 四节点 Kubernetes 迁移方案（讨论稿）

状态：完成仓库依赖核查和上游部署资料核对；已完成四节点只读盘点，原始证据见 evidence/cluster-inventory/2026-11-19；尚未部署，物理 RAID/介质与性能仍待核验。本文是目标设计，不代表已支持集群部署。日期：2026-11-19。

用户已确认：操作系统已重装，允许安装软件与重启；本轮不迁移旧数据，按全新环境部署。bond_virt 为 Agent 业务网络。其 IP/VLAN、网关、交换机配置及沙箱是否需要独立业务 IP 仍待盘点；不得直接把任意用户沙箱桥接到管理网络。

## 目标和边界

保留 Standard Loop、BYO Agent、Harness、发布版本、Endpoint、会话、Skills、Knowledge、Memory、MCP、Browser、代码执行和三类沙箱的产品行为。替换底层编排、运行时适配和共享状态管理。首阶段不增加租户 IAM、计费或运行中任务无损迁移能力。

## 已知节点

| 主机 | 管理网 bond_mgmt | 存储网 bond_mgmt.160 | 其他网络 |
| --- | --- | --- | --- |
| ebn0001 | 172.16.3.11/24 | 10.34.3.11/24 | bond_virt，图示 eno2 / 802.3ad，需核验成员及用途 |
| ebn0002 | 172.16.3.12/24 | 10.34.3.12/24 | 同上 |
| ebn0003 | 172.16.3.14/24 | 10.34.3.14/24 | 同上 |
| hci0001 | 172.16.3.15/24 | 10.34.3.15/24 | 同上 |

不在仓库保存登录密码。存储 VLAN 是 bond_mgmt 的子接口，与管理网共用物理链路；逻辑分网不等于独立带宽或独立故障域。

## 目标分层

1. Agent One：身份、Agent、版本、会话、能力策略、配额和执行记录。
2. 调度协调：持久任务领取、租约、运行时适配、状态对账和回收。
3. Kubernetes：部署平台组件、调度 Pod 和 KubeVirt 工作负载、健康检查。
4. Container 经 Kubernetes Pod/Job；MicroVM 经 Cube API，由 Cube 管理实例放置和生命周期；完整 VM 目标采用 KubeVirt。

Cube MicroVM 不能默认视为逐实例受 kube-scheduler 调度的普通 Pod。Cube 节点外部创建的 CPU/内存消耗需要纳入独立预算和准入；仅设置 Cube DaemonSet 的 requests 不构成正确的逐沙箱核算。首轮通过计算节点专用池或静态容量切分，避免 Cube 与 KubeVirt/Pod 重复承诺资源。

KubeVirt 是推荐目标，仍需验证 Guest Agent、文件传输、执行、退出码、无网络 VM、镜像身份与现有协议。过渡期可保留旧 VM 环境作为独立 Provider，但不能宣称已完成统一 Kubernetes 编排。

## 四节点放置建议

用户确认采用全融合：三台 ebn 节点同时承担 control-plane/etcd 和 Worker，hci0001 为 Worker，共 3 个控制面、4 个 Worker。实测主机名为 ebn0001/2/3 和 hci0001。

| 管理 IP | Kubernetes 角色 | 目标负载 |
| --- | --- | --- |
| 172.16.3.11 | control-plane + etcd + Worker | 平台、运行时计算、Ceph |
| 172.16.3.12 | control-plane + etcd + Worker | 平台、运行时计算、Ceph |
| 172.16.3.14 | control-plane + etcd + Worker | 平台、运行时计算、Ceph |
| 172.16.3.15 | Worker | 运行时计算、Ceph |

四节点都具备计算角色；各运行时实际覆盖范围仍需内核、KVM 和资源核验。控制节点通过明确的污点/容忍或调度策略开放计算，不再将第一台默认为纯控制节点。Cube control/compute 角色与 Kubernetes 角色分开配置。预留控制面和存储资源，对 Cube 外部沙箱消耗做静态预算切分及准入，避免与普通 Pod/KubeVirt 重复分配。

Kubernetes API 需要稳定 VIP 或外部负载均衡，VIP 已指定172.16.3.16，部署前仍须核验地址占用。三控制节点不自动带来应用、数据库和存储高可用。

## 网络和存储

- 管理网承载 SSH、Kubernetes API、节点互联、平台入口及受控内部服务。CNI 使用哪个接口，必须根据路由、MTU、交换机和容量确认。
- 存储网承载已选存储后端的客户端/复制流量，按后端显式绑定；仅有存储 IP 不代表已有 StorageClass、共享盘或 S3 服务。无外网出口时，经管理网网关/代理拉镜像，或建立离线镜像仓库。
- bond_virt 承载 Agent 业务网络；核实交换机 LACP、IP/VLAN、网关后，分别设计 Pod、Cube egress/proxy 和 KubeVirt 的业务出口。是否需要 Multus/bridge 由独立业务 IP 的需求决定，不预设所有沙箱直接二层接入。Pod/Service/Cube 子网不得与现网及 VPN 重叠。
- Cube 数据目录按目标版本核实 XFS/reflink 要求；使用经核实可用的本地数据盘，不对未知盘格式化。Cube 本地缓存不直接视为可跨节点迁移的共享盘。
- 业务数据库、对象存储、Workspace/PVC 和 Cube 自身数据分开设计。按下节 Rook-Ceph 候选设计，在硬件与网络核验后定稿。
- 默认禁止用户沙箱访问管理网、存储网、节点和集群控制面；受控模型/MCP/Browser 走显式网关。Cube hostNetwork 路径不能仅依赖普通 NetworkPolicy，必须验证 Cube egress 和宿主/上游防火墙。

## Ceph 全融合存储候选

建议在四节点上通过 Rook 管理 Ceph，前提是有可独占的裸数据盘、足够 CPU/内存及存储网络带宽。Rook 只负责管理，底层数据服务由 Ceph 提供。部署时显式列出节点和 /dev/disk/by-id 设备，不启用未知设备自动全量接管。

- 三个 MON 分散在三台不同主机；两个 MGR 跨节点。四节点有适合的数据盘时均配置 OSD，按 host 设置 CRUSH 故障域。
- 用户指定双副本：所有业务池 size=2；建议 min_size=2，副本跨主机。单节点故障可能使相关 PG 暂停 I/O，恢复第二副本后恢复；不能沿用三副本的单节点故障可用承诺。min_size=1 允许只剩一个副本时继续服务，但扩大数据丢失风险，不默认启用。系统池也应清点并显式确定副本策略。
- 双副本理论可用容量约为裸容量的一半；还要扣元数据、分配不均及恢复余量。四节点等容量时，若要求失去一台后仍能恢复双副本，理想情况下健康态已用裸容量须低于总量的 75%，实际阈值应更保守。本次拟用 12 块约 4TB 盘，约 48TB 裸容量、24TB 理论逻辑容量，初期业务配额总量建议不超过约 14TB（十进制）。
- RBD/CSI 提供数据库和 KubeVirt 持久卷；数据库仍需自身主备/复制及备份，Ceph 副本不等于数据库高可用。
- CephFS 提供确需 RWX 的 Workspace/共享文件；启用时布置 active/standby MDS。共享文件系统不解决应用并发写入冲突。
- RGW 提供 S3，用于 Skills 包、产物、文档原件、模板/快照对象等。Cube 的 S3 接入需验证所选版本接口，RGW 使用独立 bucket/凭证；若需入口冗余，配置跨节点 RGW 副本。
- Cube /data/cubelet 保留独立本地 XFS/reflink 数据区，不直接替换为 CephFS，也不默认保证 MicroVM 运行内存/本地盘随 Ceph 跨节点恢复。Ceph OSD 盘与该本地区分开。
- etcd 使用本地低延迟 SSD/NVMe，避免把 K8s 自身 etcd 放进依赖 K8s 才启动的 Ceph PVC。系统盘、etcd、Ceph OSD 和 Cube 本地数据应按实际设备规划隔离。
- Ceph 客户端与复制/恢复流量目标走 10.34.3.0/24，按 Rook 支持的 host network 或 Multus 路径显式实现，不能仅设置子网就视为完成。使用 host network 时还需核验 CSI 客户端可达性和沙箱隔离。
- 管理与存储共用 bond，回填会竞争管理带宽；建议存储承载链路至少 10GbE，较高并发优先 25GbE，具体以压测为准。设置恢复限速和资源预留，验证 OSD 故障恢复期间 etcd/API 延迟。
- 备份放到独立于这四台机器的故障域；Ceph 副本、快照均不能替代独立备份。

S0 需补充每台盘型、数量、容量、控制器/JBOD、可用裸盘与网口速率。S1 增加 Ceph 健康检查、RBD/CephFS/S3 读写、单盘/单节点故障、卷重新挂载、恢复过程和资源争用验收；VM 节点失联重启前必须有可靠隔离，避免双写。

依据：
- https://www.rook.io/docs/rook/latest-release/Getting-Started/quickstart/
- https://www.rook.io/docs/rook/latest/Getting-Started/Prerequisites/prerequisites/
- https://docs.ceph.com/en/latest/start/hardware-recommendations/

## 已确认的代码改造点

| 当前依赖 | 仓库证据 | 目标改造 |
| --- | --- | --- |
| SQLite/WAL 和 BEGIN IMMEDIATE | provider/db.py | 引入数据库访问边界，迁移 PostgreSQL；逐项处理 SQL 方言、事务、幂等及 schema migration |
| 单 Worker 文件锁与全局恢复 | provider/worker.py | 任务原子领取、worker_id、租约续期、claim generation/fencing、超时对账；恢复不可清理其他有效租约 |
| Docker 本地执行 | provider/adapter.py、browser_adapter.py、browser_composite.py、code_adapter.py | 主沙箱和 Browser/Code 子沙箱均改 Kubernetes 生命周期、执行与归属校验 |
| 本地 Cube API/Proxy、固定模板和本地创建意图 | provider/cube.py | Provider 级服务地址/鉴权/模板配置；创建意图入库；超时先对账再重试，保留不确定状态 |
| Unix socket VM Broker | provider/vm.py、vm_broker/ | KubeVirt 适配器和受控 Guest 执行通道 |
| 本地 Workspace、依赖、产物与锁 | provider/worker.py、dependencies.py 等 | 产物/包用对象存储；工作目录用合适 PVC/受控同步，版本条件写入和并发冲突检测 |
| 独立 Memory/Knowledge 删除账本 | provider/memory_forget.py、knowledge.py | 共享且独立恢复的持久账本；保留恢复后删除不复活语义，不能随业务库旧备份一起回滚 |
| 固定 profile、探测与总容量 | provider/planner.py、infra_configuration.py | Provider/节点池可配置、动态可用性、运行时预算、可追踪资源归属 |

PostgreSQL 是 Agent One 的目标数据库；Cube 数据库及 Redis 按锁定版本独立部署；当前上游示例已列出外部 PostgreSQL 选项，但不得假定旧版适配可直接切换，首期保留 chart 的 MySQL 路径。先保留数据库任务队列即可，不以新增 Redis/RabbitMQ 作为第一步前提。

资源记录至少关联 cluster/provider、runtime kind、execution、attempt、worker claim、backend ID/UID 和节点（可观测时）。删除和状态写入必须核对归属与 claim；旧 Worker 失去租约后不得提交成功结果。不能保证任意外部业务操作恰好执行一次，故障重试必须遵守业务幂等边界。

## 分阶段交付与退出条件

| 阶段 | 用户结果 | 依赖/排除 | 验收与下一决策 |
| --- | --- | --- | --- |
| S0 只读盘点 | 明确可部署拓扑、网络和容量 | SSH 可达；不安装、不改网、不重启 | 四节点 OS/内核/CPU/内存/磁盘/挂载/KVM/路由/bond/时间同步/现有负载及镜像连通性报告，决定内核、计算池和存储 |
| S1 基础设施验证 | K8s 上三运行时最小闭环 | S0 完成、空闲 VIP/CIDR/磁盘明确；暂不迁移业务 | 固定版本矩阵，分别创建/执行/取文件/销毁 Pod、Cube MicroVM、KubeVirt VM；验证网络隔离、故障与资源预算；决定是否采用所选 Cube/CNI/内核组合 |
| S2 平台接入 | 保留既有产品能力的集群候选 | S1 通过；先单活协调器，不扩 Worker | 主/子适配、共享数据、删除账本和运行时关系验证通过；决定是否允许并发 |
| S3 并发与恢复 | 多 Worker 安全运行 | S2 完成，任务归属/租约/fencing 已实现 | 重复领取、超时创建、Worker/节点断开、取消、清理重试测试；无重复资源、无误清理有效任务；不承诺运行中任务无损迁移 |
| S4 迁移与切换 | 四节点平台承接原能力 | 明确迁移数据范围；备份与停写窗口 | 三运行时真实 Agent + Browser/Code + 模型/MCP + 会话/Memory/Knowledge 回归、恢复及删除保护验收；再切入口 |

旧系统在新环境通过验收前保留。切换前停写或排空任务，迁移数据库和全部依赖资源并校验 ID、归属与引用。新库产生写入后回退需要明确数据对账，不能直接切回旧库。单节点故障需区分控制面可用、任务可重试和原任务继续执行三种不同结果。

本轮依据用户确认跳过历史数据迁移：S4 改为全新账户、模板、能力、测试 Agent 初始化及端到端验收；旧平台不改动。上段迁移流程仅供未来启用迁移时参考。

## 上游依据与限制

- Cube Kubernetes 说明：https://cubesandbox.com/guide/kubernetes/ （核查时仍标预览版，包含节点压力驱逐及升级网络限制）。
- Cube 安装：https://github.com/TencentCloud/CubeSandbox/blob/master/docs/guide/kubernetes/install.md （数据盘、hostNetwork、CNI 和节点准备约束）。
- Cube 组件：https://github.com/TencentCloud/CubeSandbox/blob/master/docs/guide/kubernetes/architecture.md （CubeAPI、CubeMaster、CubeOps、CubeProxy 和 MySQL/Redis 等职责）。
- KubeVirt：https://kubevirt.io/user-guide/cluster_admin/installation/ （KVM 验证、宿主内核兼容与容器运行时要求）。

上游 master 文档会变动；S1 必须固定 chart、组件镜像 digest、Kubernetes、CNI、CSI 和宿主内核版本。仓库旧 Cube 适配器标注 v0.7.3，不能推定与当前 chart 的接口完全兼容。

## 待明确事项

已确认硬件、OS、候选磁盘与链路速率，详见盘点报告；仍需核验 PERC 映射/物理介质、LACP 和性能；bond_virt 的 VLAN/IP/网关；镜像/软件源和模型出口；API 与业务入口 VIP/域名；优先验证还是生产可用，以及并发/故障恢复目标。已确认允许安装和重启、系统已重装、本轮不迁移旧数据。

## 当前审核入口

以《四节点部署实施方案-审核稿.md》和《现有设备盘点报告-2026-11-19.md》为本轮具体方案；Ceph 双副本覆盖此前三副本建议。用户要求审核后部署，当前不得执行安装、磁盘初始化、网络修改或重启。

## 2026-11-19 用户参数更新

Kubernetes指定1.32，拟锁定最终补丁1.32.13（上游已结束支持）；API VIP为172.16.3.16；bond_virt为VLAN 200–4000的业务trunk，每用户VPC占一个VLAN；NTP使用公共服务。VPC生命周期、VLAN分配和三运行时网络接入属于新增实现范围，详见部署审核稿。当前仍仅准备方案，未获部署审批。
