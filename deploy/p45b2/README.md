> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P4.5B2/B3/B4 运行说明

Provider v0.8.0/schema5 将 MCP、真实模型与 Session 小切片合并为一个发布。Guest 网络策略与 VM 1 CPU/768MiB/4GiB 均维持。服务只在 localhost:18100；仅可信 Worker 启动固定 MCP stdio 程序，无新监听端口。

## 固定 MCP

官方 SDK mcp==2.3.0，28 个 wheel 的版本和 PyPI 摘要固定在 `provider/mcp-requirements.lock`，构建独立 `/opt/mcp-venv`，不会升级 Provider Pydantic。实际协议版本以证据为准。stdio 服务是本项目的公开只读参考服务，SDK MCPServer / Client 承担真实协议；不是模拟 JSON RPC，也不是已经接入外部 SaaS。

`GET /agentone/v1/mcp-catalog` 返回 runtime-docs-v1：runtime_info（kind为vm/microvm/container）、workspace_rules（无参数）。在新 Revision 上绑定 `mcp_binding={server_id,tools}`；不允许任意地址或命令。list_tools 真实查询后只返回允许项；未授权工具不会发送给下游。

Worker bridge 与 stdio 服务属于同一可信控制面；不宣称为任意 MCP 服务提供独立隔离。SDK 为 stdio 创建新会话，固定服务通过 Linux parent-death signal 和父 PID 检查回收，Worker 回收被收养的孤儿子进程。真实取消/协议校验失败的进程回收验证见 mcp-lifecycle.json。

## 真实模型

新 Revision 可绑定 `model_binding={"connection_id":"deepseek-anthropic-v1"}`。目前仅实验 user-a 允许，其他 owner 不能使用该私有连接。配置仅在 `/etc/agent-one-lab/model.json`，root:10001 0440，只挂载 Worker `/run/secrets/model.json:ro`；API、guest和镜像不含凭据。不要将真实token复制到终端命令、源码、文档或证据。

连接固定 DeepSeek Anthropic 兼容 HTTPS `/anthropic/v1/messages`，使用 x-api-key；禁用重定向/代理。按用户原名 deepseek-v4-pro[1m] 已实测。模型请求 max_tokens512、thinking disabled；Claude Code 的环境变量不等同于此 Agent 的运行配置。此项证明真实模型/工具循环，不承诺 1M 上下文、max effort 推理或所有 Anthropic 功能。

每执行最多4个模型请求，Memory/MCP/Model 合计16个序号；messages最多8条、工具定义仅固定runtime_info。请求/响应4096 UTF-8字节，含中文边界测试。模型父进程最多35秒，持续检查取消/租约/任务期限；SDK等待45秒，任务 timeout 可到300秒，含模型时间。MCP最多5秒、Guest等待8秒。当前只读参考工具适用该较短 MCP 超时。

## 调用语义

Guest SDK `call('mcp.list')`、`call('mcp.call','runtime_info',{'kind':'vm'})`、`call('model.call',messages=[...],tools=[...])`。请求可附可选 system（<=1024 UTF-8字节），业务指令和消息均由 Agent 提供。模型结果包含真实content/model/usage，Agent自己处理tool_use/tool_result；参考 `examples/langgraph-memory-agent/combined.py`。Model配置模式通过绑定记录，实际请求事实以CAPABILITY_CALL/usage为准。

MCP/Model先写PENDING并释放数据库锁；响应后再次检查当前授权。未知结果不自动重试，重放PENDING返回RESULT_UNKNOWN；结果可能已产生供应商费用。取消不能撤回已发出的模型请求，也不能回滚B1已提交Memory。每次调用审计只存kind/op/tool/status/duration/model/usage/协议等元数据，参数和结果仅存在私有请求/缓存中，不复制本地。

`DELETE /agentone/v1/service-revisions/{id}/mcp-binding` 或 `model-binding` 永久撤销，运行中响应会丢弃，后续调用拒绝。旧Artifact中已返回的副本不会被撤回。跨能力相同序号复用拒绝，同内容重放只返回缓存，不重复发模型请求。

## Session

`POST /agentone/v1/sessions {name,workspace_id}` 创建 owner-scoped Session；调用 Revision 时附 `session_id`。必须与 Revision 的 Workspace 相同，当前执行将关联该 Session；无 Session 的旧请求保持原摘要。

GET Session 返回按创建顺序排列的前100条关联执行；运行中不能DELETE关闭。关闭后新调用拒绝，旧幂等请求仍返回原执行。关闭不删除Memory、Workspace或Artifact。Session是持久关联，不是自动对话历史、自动长期记忆或完整聊天产品；Agent按自己的Loop传递模型消息。

## 复现与恢复

依赖锁构建用官方PyPI wheel并核对hash。完整镜像、锁文件及服务器wheel缓存 `build/p45b2/wheels` 可用于恢复；构建脚本保留现有网络构建入口，离线恢复优先使用保留镜像。LangGraph guest ZIP与A2相同。

核心测试：`python3 -m unittest discover -s tests -p '*core.py' -v`。
真实验收：`python3 validation/p45b234_acceptance.py`，有小量真实模型费用，不要反复耗尽测试Asset/Version配额。运行中断需先检查待清理资源，再重跑专用资产；不得删除用户既有资产绕过额度。

schema5附加 external_bindings/external_calls/agent_sessions。服务器在线备份 `backups/provider-pre-p45b234.sqlite3`（0600，schema4）；旧环境 `deploy/p1/.env.p45b1-baseline`。回退前停止新模型/MCP/Session调用并处置任务，不能在旧代码上开放带新绑定或Session的Revision；完整数据回退先保全新数据，选择一致恢复点。数据库含用户代码、Memory/Workspace、模型请求/响应缓存，不可导出为脱敏证据。
