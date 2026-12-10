# v62a Session 模式与 Project（实施，2026-12-06）

状态：预览候选 `v61-preview-20261206-28`（v62 第一增量）；生产为 v61 候选 26。
依据：[计划调整](v61-v63-开发计划调整-20261206.md)

## 1 Session 模式

- `service_mode=session` 启用；模式在创建时固定，切换需新建服务。
- `worker` 仍拒绝，留到 v63。
- Session 模式服务：
  - 使用独立 Session Store（沿用 v60.5a）；
  - `memory_scope=project`：同一项目、同一最终用户的长期记忆共享；
  - 会话可关联 Project。
- 服务创建向导增加服务模式选择：Service / Session / Worker（Worker 禁用）。

## 2 Project

- 服务详情（Session 模式）新增“项目”卡片：
  - 列出项目、外部引用、状态、创建时间；
  - 创建项目（名称）。
- 新建会话时可选项目；不选则项目为空。
- Endpoint 创建会话支持 `project_id`。
- Project 仍为轻量对象，不做完整项目管理。

## 3 记忆作用域

- Session 模式下 `memory_scope_context` 把 `project_id` 注入记忆分区。
- 长期记忆按“服务 + 最终用户 + 项目”隔离；同项目跨会话共享，项目之间不共享。
- 会话记忆仍按 session 隔离。

## 4 验证

- 预览候选 28 Pod 内独立 `agentone_tool_test`：**40 tests OK**。
  - Session 模式创建、`memory_scope=project`、Project 创建与会话关联；
  - 两个项目相同 key 的长期记忆互不可见；
  - Worker 模式仍拒绝。
- 镜像 `docker.io/agentone/phase1@sha256:729bbed6…`；`api.py 3cc23921…`、`product.py ae5d3a5a…`、`app.js` 修复创建服务表单提交；`index.html` 引用 `?v=20261206-47`。
- 备份：`/root/agentone-v60-20261205-work/v62-preview-20261206-28/`。

## 5 未完成（v62b）

- 会话亲和运行时：同一会话跨 Turn 复用运行时与工作区。
- Workspace-lite：项目级持久文件、工具会话复用、沙箱模板版本绑定。
- 会话级空闲回收（`idle_seconds`）。
- 长任务资源画像与会话恢复边界。

## 6 修复

- 创建服务表单的“创建服务”按钮没有 `type="button"`，点击会触发表单原生提交，浏览器 GET `/?` 被后端按 workload 凭据拒绝，前端显示 `workload credential cannot use this API`。
- 已改为 `type="button"`，并给表单加 `onsubmit preventDefault`。

## 7 验收建议

1. 创建 Session 模式服务，服务详情出现“项目”卡片。
2. 创建两个项目，并各建一个会话。
3. 同一项目跨会话的长期记忆共享，两个项目之间隔离。
4. Worker 模式仍不可创建。
5. 现有 Service 模式服务行为不变。
