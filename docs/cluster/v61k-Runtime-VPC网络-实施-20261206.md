# v61k Runtime VPC 网络（实施，2026-12-06）

状态：预览候选 `v61-preview-20261206-20` 已部署；生产仍为 v60 候选 30。
依据：[计划调整](v61-v63-开发计划调整-20261206.md)

## 1 服务网络

- 服务运行配置 `network_mode` 支持 `public|vpc`。
- 选择 VPC 时，`runtime_config.network_config.vpc_id` 必填。
- 部署/切换修订时校验 VPC：必须属于当前 owner 且状态 ACTIVE；表不存在时明确拒绝。
- 控制台创建服务与运行配置增加 VPC 下拉；未选 VPC 不能提交 VPC 网络。

## 2 Runtime 应用

- 任务 payload 携带 `runtime_config.network_mode` 与 `vpc_id`。
- Container Runtime 通过 Multus/Whereabouts 网络注解接入 `vpc-<id>`，标签记录 VPC。
- VM Runtime 沿用现有 VPC 地址/MAC 分配流程。
- 未选择 VPC 时保持公网/平台入口行为。

## 3 验证

- 预览候选 20 Pod 内独立 `agentone_tool_test`：**39 tests OK**。
  - 新增：VPC 绑定写入服务修订；不存在的 VPC 被拒绝。
- 镜像 `docker.io/agentone/phase1@sha256:b1e28b84…`；`app.js dacaa056…`；`index.html` 引用 `?v=20261206-40`。
- 备份：`/root/agentone-v60-20261205-work/v61-preview-20261206-20/`。

## 4 未完成

- 协议执行：MCP / A2A / AG-UI 仍禁用，下一增量。
- VPC 节点就绪检查与跨节点网络验收；当前只校验 VPC 记录状态。
- 身份 scopes 与网络策略联动。
- 预热池/弹性仍留 v64。

## 5 验收建议

1. 创建服务选择 VPC 网络，必须选一个 ACTIVE VPC。
2. 未选 VPC 时不能提交；不存在的 VPC 应被拒绝。
3. Container 服务实际创建时应带 VPC 网络注解；VM 服务应分配 VPC 地址。
4. public 网络服务行为不变。
