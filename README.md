# AgentOne

集群版历史：[基础部署至 v46 迭代记录](docs/cluster/集群版迭代记录-v1-v46.md)（版本口径、验收里程碑及未完成项）。

## 当前发布（2026-11-28）

正式与预览已固定到 `batch-a-v43-v46-release-20261128` 的同一摘要。发布范围、已验收结果和未交付限制见[发布记录](docs/cluster/v43-v46-正式发布-2026-11-28.md)。下文旧版本描述保留为历史记录。

AgentOne 面向企业与开发者提供 Agent 构建、接入、版本发布和运行管理。支持配置式 Standard Loop 与 BYO；目标包括客户自定义镜像接入，以及模型、工具、知识和记忆治理。

## 当前主线（2026-11-22 仓库基线）

当前主线是 **四节点集群版**，不是原单机实验室。Kubernetes 1.32 编排 Container、CubeSandbox microVM 和 KubeVirt VM，持久文件、块和对象存储来自独立 cephadm 管理的 Ceph。

Batch A 已交付主功能闭环；Batch B（客户应用/最终用户隔离、Memory/Skills/Knowledge/固定 MCP、BYO Container/代码/Browser 工具）已在单租户边界内完成；控制台产品化 P0–P3 已部署。当前线上与预览镜像为 `agentone/phase1:batch-a-v41`（Tab 与生命周期管理统一发布，见 [v41 发布记录](docs/cluster/v41-Tab与生命周期统一部署-2026-11-23.md)）。本仓库是源码/部署基线，不能仅凭文档宣称工作区与线上镜像逐字节一致。

- 产品和范围依据：[产品目标与功能基线](docs/cluster/AgentOne-产品目标与功能基线.md)。
- 当前状态：[Batch B 实施报告](docs/cluster/BatchB-实施报告.md)、[控制台产品化计划](docs/cluster/控制台产品化-设计与实施计划-2026-11-21.md)、[Batch A 验收报告](docs/cluster/BatchA-验收报告.md)。
- 内网试用入口：<http://172.16.3.14:30088/>，备用 <http://172.16.3.15:30088/>；`.11` NodePort 偶发超时仍需定位。令牌从节点 root 私有文件领取，不写入仓库。
- 后续方向：v32 用户验收、隔离预览的 Memory/向量能力（Mem0/Qdrant/BGE-M3）、性能基线与 warm pool 实验。公共云 IAM/计费/多区域/服务目录尚未实现。

当前仅适合受控内部试用：单实例 PostgreSQL；单租户起点；无完整多租户 IAM/SSO、计费、多区域或 HA/DR/SLO 承诺。microVM 为 proxy-only，不承诺 VPC 二层或 guest 本地 DNS；VM 根盘为临时 containerDisk。网络安全遗留、模型 Key 轮换和产品层故障恢复演练的关闭状态须以实际证据为准。

## 先读这些

1. [开发规则](AGENTS.md)（Claude 同时读取 [CLAUDE.md](CLAUDE.md)）。
2. [当前集群文档索引](docs/cluster/README.md)。
3. [仓库基线与目录边界](docs/cluster/仓库基线与目录边界.md)。
4. [当前/历史测试入口](tests/README.md)。

## 代码与部署入口

| 路径 | 定位 |
| --- | --- |
| `agentone/` | 当前集群 API、产品、Worker、运行时、网络控制与 Web |
| `provider/task_ledger.py` | 当前仍使用的 PostgreSQL 账本；不能随旧 Provider 归档 |
| `provider/` 其他模块、`console/` | 单机产品实现和待复用模块，不能默认当作集群入口 |
| `deploy/phase1/` | 当前平台构建、部署、备份和验收入口；目录名不表示只支持 P1 |
| `deploy/phase3/` | 当前 VPC/netd、隔离和统一代理清单；不能被平台升级漏掉 |
| `deploy/cluster/` | 集群基础设施、独立 Ceph/CSI 和 Cube 本地 fork |
| `docs/cluster/` | 集群产品基线、架构、进展、交付和仓库交接 |
| `tests/` | 当前与历史测试共存，按测试索引选择，勿混报 |

平台操作见 [部署说明](deploy/phase1/README.md)。Cube 只走 `deploy/cluster/deploy-cube.sh`，CSI 只走 `deploy/cluster/cephadm/apply-csi.sh`。不要递归 apply 整个 deploy 目录；其中包含历史方案、Rook 和一次性磁盘准备脚本。

## 历史参考

根 `VERSION` 的 `0.3.0` 保留给旧版打包流程，不是集群版版本号。集群状态按部署清单、镜像、交付报告和 Git 基线追踪，待统一版本策略后再迁移。

- [旧单机 README 快照](docs/legacy/README-single-node-v04.md)
- [旧版产品资料](docs/product-guide/README.md)
- [旧服务器记录](SERVER-NOTES.md)

旧版 v0.3.0/v0.4.0-rc.1 的功能和测试数属于历史证据，不能代替当前集群验收。
