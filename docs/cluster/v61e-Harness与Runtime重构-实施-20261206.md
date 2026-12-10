# v61e Harness 与 Runtime 重构（实施，2026-12-06）

状态：预览候选 `v61-preview-20261206-11` 已部署；生产仍为 v60 候选 30。
依据：AgentKit Harness / AgentCore Harness–Runtime 映射讨论。

## 1 对象语义

| AgentOne | 对应 | 职责 |
| --- | --- | --- |
| 智能体（Agent） | Harness | 逻辑、能力声明、槽位上限、默认值 |
| 智能体服务（Service） | Runtime | 部署单元：逻辑来源、镜像、接入方式、网络、生命周期、Endpoint、全部具体资源绑定 |

- 智能体版本不再保存具体 MCP / 沙箱 / 知识库 / 技能资源。
- 服务修订是唯一保存具体绑定的地方：模型、Memory 实例、MCP、沙箱、知识库、技能。
- 服务创建必须完成运行载体与资源绑定；从智能体“部署服务”改为跳转服务创建向导。

## 2 智能体能力页

- 保留 Memory 勾选（会话 / 长期 / 自动抽取范围）。
- 新增“能力支持”勾选：MCP、沙箱、Code、Browser、知识库、技能。
- 槽位上限：沙箱工具、MCP 服务、知识库版本、技能版本；不支持时上限为 0。
- 移除具体 Skills / Knowledge 多选、MCP 槽位、沙箱槽位编辑器。
- 版本能力只写声明：`slot_policy`（含 `sandbox_kinds`）与 memory；具体资源数组为空。

## 3 服务 Runtime 配置

服务修订新增：

- `source_type`：`harness` | `custom`
- `runtime_config`：`protocol`、`network_mode`、`network_config`、`lifecycle`、`resources`、`environment`、`image_ref`、`image_digest`

已支持：

- **Harness Runtime**：引用已发布智能体版本；平台运行时或该版本镜像。
- **Custom Runtime**：直接选择镜像仓库中扫描通过、已批准的镜像；不创建用户可见智能体，内部仅保存运行时规格（`spec.runtime_only=true`，智能体列表不展示）。
- 接入方式：本期只启用平台 HTTP 会话接口；MCP / A2A / AG-UI 在 API 与 UI 均拒绝/禁用，避免“可选但不可运行”。
- 网络、生命周期、资源字段已保存并展示，运行执行尚未应用，文档与 UI 标注为后续。

服务创建向导新增：

- 逻辑来源：已发布智能体 / 自定义运行时镜像
- 运行载体：镜像、接入方式、网络、空闲超时、最长运行、CPU/内存
- 资源绑定：模型、Memory、MCP、沙箱、知识库、技能

服务详情“运行配置”Tab 增加接入方式、运行镜像、逻辑来源，并可在新修订中修改协议/网络/生命周期/资源。

## 4 验证

- 预览候选 11 Pod 内独立 `agentone_tool_test`：**30 tests OK**。
  - 新增：自定义 Runtime 写入服务修订；未来协议被拒绝。
- 镜像 `docker.io/agentone/phase1@sha256:8f58de0a…`；
  `api.py 7ccab41c…`、`product.py 69958c49…`、`capabilities.py e7e0fc8f…`、`store.py e2e50459…`、`app.js ffc07357…`。
- `/next/app.js` 哈希一致，`index.html` 引用 `app.js?v=20261206-32`；API/Worker/Reconciler 0 重启。
- 备份：`/root/agentone-v60-20261205-work/v61-preview-20261206-11/`。

## 5 未完成

- MCP / A2A / AG-UI 接入方式执行链路。
- VPC 网络、生命周期与资源规格实际应用。
- 自定义 Runtime 的协议适配与端口/健康检查。
- 模型网关主备、统一出口凭证、Agent 身份、技能分发。

## 6 验收建议

1. 智能体能力页只剩能力勾选与槽位上限，没有具体 MCP/沙箱/知识库/技能选择。
2. 从智能体点“部署服务”应进入创建服务向导，并预选该智能体与发布版本。
3. 创建服务分别走 Harness 与自定义镜像；自定义镜像必选，协议仅 HTTP。
4. 服务详情运行配置 Tab 展示接入方式、镜像、网络/生命周期，并可生成新修订。
5. 新服务必须绑定具体模型与资源；智能体版本本身不再携带具体资源。
