# AgentOne

集群版历史：[基础部署至 v46 迭代记录](docs/cluster/集群版迭代记录-v1-v46.md)（版本口径、验收里程碑及未完成项）。

## 当前发布（2026-12-05）

生产为 **v60 候选 02**（`sha256:65b41e53…`）；预览已升级 **v60.5a 候选 06**（`sha256:7d14cdfb…`），新增服务模式、专属会话存储与会话存储页面，等待 UI 验证，生产未升级。生产已完成镜像、配置、健康、静态资源、只读 API 与合成真实模型验收；v59 回归与 v60 API 级验收在预览完成。登录浏览器验收和外部 MCP 客户端点验收尚未执行。候选/线上隔离、发布校验与差异、完整回退、工单恢复/取消、失败解释及 Execution 证据已交付；控制台采用纯文字侧栏的新桌面样式。实际范围、验证边界、备份和回退见 [v59 发布记录](docs/cluster/v59-正式发布-20261204.md)、[v60 预览验收](docs/cluster/v60-预览验收-20261205.md) 与 [v60 生产发布](docs/cluster/v60-生产发布-20261205.md)。后文旧版本描述保留为历史记录。

AgentOne 面向企业与开发者提供 Agent 构建、接入、版本发布和运行管理。支持配置式 Standard Loop 与 BYO；目标包括客户自定义镜像接入，以及模型、工具、知识和记忆治理。

## 集群主线

当前主线是 **四节点集群版**，不是原单机实验室。Kubernetes 1.32 编排 Container、CubeSandbox microVM 和 KubeVirt VM，持久文件、块和对象存储来自独立 cephadm 管理的 Ceph。

Batch A/B 与控制台已在既定边界内交付；后续模型网关、Memory 实例、Loop 预算、应用客户端等已验证能力于 2026-11-28 正式发布。原规划仍有缺口，见[发布记录](docs/cluster/v43-v46-正式发布-2026-11-28.md)及[闭环交付计划](docs/cluster/v43-v46-闭环交付计划.md)。

- 开发分支：`codex/agentone-v43a-gateway-memory`；名称沿用，但内容已覆盖当前 v43–v46 发布。
- 仓库：[alexdiudiu/agentone](https://github.com/alexdiudiu/agentone)；本地归并与历史保留规则见[工作区归并记录](docs/cluster/仓库归并与后续开发入口-2026-11-28.md)。
- 产品依据：[产品目标与功能基线](docs/cluster/AgentOne-产品目标与功能基线.md)。
- 正式入口：<http://172.16.3.14:30088/>；预览入口：<http://172.16.3.14:30091/>。令牌由节点私有文件领取。
- 当前镜像来源见 [v59 源码摘要清单](deploy/phase1/v59-release-20261204.json)；`74ffeb8` 是 2026-11-28 的历史构建基线，不代表当前镜像。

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
