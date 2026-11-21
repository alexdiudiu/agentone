> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P4.5B1 运行与恢复

本切片新增 Memory capability，不包括真实 MCP 或模型。Provider v0.7.0/schema 4；API 仍为 localhost:18100。VM 仍 1 CPU / 768 MiB / 4 GiB，无网卡；MicroVM 禁止出站。代码不增加网络端口、宿主挂载或 guest 凭据。

## 使用

以 owner 身份创建 `POST /agentone/v1/memory-namespaces {"name":"my-memory"}`，将返回的 ID 绑定到新 Service Revision：

```json
{
  "version_id":"av-...",
  "workspace_id":"ws-...",
  "runtime_kind":"vm",
  "memory_binding":{"namespace_id":"mem-...","operations":["get","put"]}
}
```

Version 可以是 stdlib-v1 或既有固定 langgraph-v1；只要绑定 Memory，执行上下文就包含 `capabilities.memory.client_path`。参考资产 `examples/langgraph-memory-agent/agent.py`，通过 runpy 加载固定来宾 SDK，并在真实 LangGraph StructuredTool 中调用 Memory。用户提供的 key/value 始终视为不可信数据；不能指定 namespace、用户、路径或 URL。

SDK `call('get','counter')` 返回 `{seq,ok,found,value}`，`call('put','counter',7)` 返回 `{seq,ok}`，`call('delete','counter')` 返回 `{seq,ok,deleted}`。拒绝为 `{seq,ok:false,error}`；Agent 自己决定业务如何处理拒绝。SDK 每次最多等 8 秒，不自动重试；未知响应应视为该操作结果未知，可由审计查询确认，不能换序号盲目重写。每执行最多 16 次，key <=64 ASCII 安全字符，value JSON <=1024 字节；namespace 最多32键/32768字节，每 owner 最多8个活动 namespace。namespace 累积4096次调用后拒绝新调用，删除仍可用。

同序号和同请求只返回持久化结果；不同请求复用序号或跳号使执行失败。重放仍要求当前执行与租约有效，且不能越过已撤销/删除策略返回缓存内容。固定文件 mailbox 每轮通过可信 Adapter 控制读取；不用 guest 网络、宿主路径或 bearer token。Agent 可以破坏自己的 mailbox 导致失败，不能提升服务端授权。

## 撤销、删除、查询

- `DELETE /agentone/v1/service-revisions/{id}/memory-binding` 永久撤销绑定，后续新调用返回 BINDING_REVOKED。新绑定需新 Revision。
- `GET /agentone/v1/memory-namespaces/{id}` 仅返回元数据、文档数和大小，不直接暴露值。
- `GET /agentone/v1/memory-namespaces/{id}/events?after=0` 每页最多100项，使用最后一项 cursor 翻页；返回 execution/seq/op/status/time，不包含 key/value。
- `DELETE /agentone/v1/memory-namespaces/{id}` 擦除活动文档、清除既有调用响应内容、撤销引用绑定，保留无内容审计。后续调用返回 NAMESPACE_DELETED。备份和 Agent 已取得副本需单独按保留规则处理。

Memory 是每次操作即时提交，Workspace 仍在任务成功收集时显式提交。取消/超时/Worker 崩溃不会回滚已经提交的 Memory；证据中分别观察 CAPABILITY_CALL 与任务最终状态。Worker 重启仍将未知任务失败并回收，不尝试续跑外部副作用。

## 验证和恢复

```sh
python3 -m unittest discover -s tests -p '*core.py' -v
python3 validation/p45b1_acceptance.py
```

测试会创建自己的参考 Asset/Version/Revision，完成后删除 namespace/Workspace；不可无限重跑耗尽固定 Asset/Version 配额。测试用户原有资源不可清空来绕过配额。

升级前服务器在线备份 `backups/provider-pre-p45b1.sqlite3`（0600），A2 环境引用 `deploy/p1/.env.p45a2-baseline`。schema4仅附加表，不重写旧请求/配置哈希。旧镜像不理解 Memory：回退前先停止新调用，处置排队/活动的绑定任务；不能在旧代码上开放带绑定 Revision。若完整回退数据，先独立保全升级后新数据，再选择一致数据库和产物恢复点，不自动恢复旧备份覆盖新增记忆。优先前进修复。

数据库、调用响应缓存、Agent源码/Workspace/Memory都可能含私有内容，禁止作为脱敏证据复制到本地。只取回已审核的测试结果、聚合健康和测试日志。
