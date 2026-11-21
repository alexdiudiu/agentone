> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P4.5A1 接入与 Workspace 运行说明

本阶段是 BYO 接入基础能力，受限格式为标准库 Python 单文件，不是任意 Python 环境。LangGraph、真实模型、MCP 和 Memory 未在本阶段验收。

## 服务与数据

继续使用 `agentone-provider-lab.service`，服务器本地 `127.0.0.1:18100`。产品原型路由 `/agentone/v1`，原 Runtime 路由 `/api/v1` 保持兼容。新增 `provider/agent_api.py` 与 `provider/agent_domain.py`，同进程部署但保留产品对象模块边界。

SQLite 位于 `/var/lib/agent-one-lab/provider.sqlite3`，schema 新增版本 2。Agent 代码、Workspace 快照（有界 base64）和审计元数据保存在此库；因此备份包含用户代码与文件，不能当作脱敏证据外传。产物仍在 `/var/lib/agent-one-lab/artifacts`。没有给来宾挂宿主数据目录，也没有增加公共网络入口。

## 主要 API

| 操作 | 路由 |
| --- | --- |
| 登记 Asset | `POST /agentone/v1/assets`，`{name}` |
| 创建 Version | `POST /agentone/v1/assets/{id}/versions`，`{source_b64,sha256,protocol}` |
| 查询 Version | `GET /agentone/v1/versions/{id}`，不返回源码内容 |
| 创建 Workspace | `POST /agentone/v1/workspaces`，`{name}` |
| 查询内容与版本 | `GET /agentone/v1/workspaces/{id}` |
| 替换文件快照 | `PUT /agentone/v1/workspaces/{id}/files`，`{expected_revision,files:{name:base64}}` |
| 删除文件内容 | `DELETE /agentone/v1/workspaces/{id}` |
| 查看审计元数据 | `GET /agentone/v1/workspaces/{id}/events` |
| 发布不可变 Revision | `POST /agentone/v1/service-revisions`，`{version_id,workspace_id,runtime_kind,required_isolation,timeout_seconds}` |
| 调用 Revision | `POST /agentone/v1/service-revisions/{id}/executions`，`{expected_workspace_revision,input}`，带 `Idempotency-Key` |
| 观察/取消/下载 | 复用 `/api/v1/executions/{id}`、events、cancel 与 Artifact 下载 |

字段和大小限制见 [规格](../../docs/P4.5A-产品与技术规格.md)。Owner 检查包含绑定操作；不能用自己 Revision 绑定他人 Version/Workspace。产品资源所有者范围不因角色为 admin 自动扩大；现有 Provider 管理员仍按原规则查看 Infra Execution。

## Agent 协议

Agent 读取 stdin JSON，输出 stdout 单个 JSON 对象。stdout 不能混入日志，日志写 stderr；当前日志在任务结束时收集，不是实时事件流。

```json
{"protocol":"agentone-python-v1","result":{"answer":"done"},"workspace_commit":{"files":["state.json"]}}
```

Workspace 路径在输入 `workspace.path`（当前 `/workspace/data`）。声明的 files 是完整持久文件清单；未声明的文件不保留。省略 workspace_commit 表示不更新；空清单表示更新为空快照。

平台只将结果、声明文件与元数据提交到宿主。来宾改写文件不代表持久化；成功提交与 Execution/Job/Artifact 原子记录，取消、非零退出、协议错误、超时或未完成时 Worker 中断均不提交。成功事务已提交后 Worker 中断只回收实例，不回退文件。数据库回滚可能留下未注册的临时产物文件，但不会通过 Artifact API 暴露；文件垃圾回收留后续维护。

BYO 最低独立内核，自动选择默认 MicroVM；可选择 VM，规格仍为 1 CPU / 768 MiB / 4 GiB。Container 不运行此版本的 BYO 代码。

## 验证与恢复

```sh
cd /opt/agent-one-lab
python3 -m unittest discover -s tests -p '*core.py'
PYTHONPATH=. python3 validation/p45a_acceptance.py
```

验收脚本会登记独立契约示例、在 MicroVM/VM 上执行、注入用户代码级失败与 Worker SIGKILL，最终删除测试 Workspace 内容；Asset/Version/Revision 元数据保留为证据。重复运行会消耗测试用户的资源额度，不能无限重复运行当作压测。示例位于 `examples/agent-contract`，明确不代表外部框架或真实模型。

P4 回退环境保留为服务器 `deploy/p1/.env.p4-baseline`；升级前 SQLite 在线备份 `backups/provider-pre-p45a.sqlite3`，0600，仅服务器保存。回退前停止准入、取消所有排队 BYO 执行并确认所有 Runtime Lease RELEASED；旧 Worker 不认识新 BYO 任务种类。附加表可以保留但旧版本无对应接口；不要直接恢复旧数据库而丢弃阶段之后的用户代码/Workspace。需要完整还原时，先另外归档新数据，再以明确恢复点恢复数据库和匹配产物目录。

LangGraph 接入需要受控预构建的依赖环境与单独的协议/模型 Gate，不能临时放开沙箱网络安装依赖。现有 Cube 模板和 VM 基础镜像身份保持原值。
