# Claude 接手入口

先阅读并遵循本仓库 [AGENTS.md](AGENTS.md)，再读 [当前文档索引](docs/cluster/README.md) 和 [仓库基线与目录边界](docs/cluster/仓库基线与目录边界.md)。这里不复制另一套规则。

用户已确认由 Claude 继续开发。以 [v64 修复至 v72 分阶段交付计划](docs/cluster/AgentOne-v64修复至v72-分阶段交付计划.md) 为接手路线，**先做 v64.1**。结合 [v55–v64 交接](docs/cluster/Codex评审-v55至v64-交接-20261208.md) 和 [Codex 评审及复验](docs/cluster/Codex评审-v55至v64-结果-20261208.md) 核对工作区与现场。

最近实测生产和预览 API 均为候选 46（`sha256:c89ac821…`），登录和用量 API 已恢复。当时出口代理为 `0/2 Ready`，从复核代理 Pod、就绪探针和 Endpoint 开始，验证预览外部调用链路。历史事故授权不自动延续到共享节点网络变更。v64.1 完成后按路线图推进空库初始化、Runtime 调度与会话修订固定、完整回退、Memory 解绑，再处理池契约与测试收口。

Runtime 口径以用户确认决定为准。继承服务按发布的智能体版本选择 Container、VM 或 microVM，独立创建的服务按自身配置选择。旧会话继续使用固定修订。保留现有未提交改动，核查 `git status` 后按文件操作。节点制品写入前验证 `/data/agentone-artifacts` 实际挂载为 CephFS。

根 `VERSION`、`SERVER-NOTES.md`、旧 `console/` 与单机部署资料是历史参考。当前代码仍依赖 `provider/task_ledger.py`。

后续批次开始前核对工作区、当前规格及现场状态，保留已有修改。仓库整理未修改线上，也未替代网络安全整改、模型密钥轮换和产品故障恢复验收。
