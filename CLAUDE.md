# Claude 接手入口

先阅读并遵循本仓库 [AGENTS.md](AGENTS.md)，再读 [当前文档索引](docs/cluster/README.md) 和 [仓库基线与目录边界](docs/cluster/仓库基线与目录边界.md)。这里不复制另一套规则。

当前为四节点集群版，当前线上与预览部署镜像均为 `agentone/phase1:batch-a-v41`（2026-11-23 Tab 与生命周期统一发布，验证与回退限制见 [v41 发布记录](docs/cluster/v41-Tab与生命周期统一部署-2026-11-23.md)）；Batch A 交付记录为 `batch-a-v12`，Batch B 已在既定单租户边界内完成。根 `VERSION`、`SERVER-NOTES.md`、旧 `console/` 与单机部署资料不能作为当前主线入口。当前代码仍依赖 `provider/task_ledger.py`，不能整体归档 Provider。

后续批次开始前核对工作区、当前规格及现场状态，保留已有修改。仓库整理未修改线上，也未替代网络安全整改、模型密钥轮换和产品故障恢复验收。
