> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# A2：LangGraph 固定依赖与框架接入运行说明

## 范围

Profile `langgraph-v1`：真实 LangGraph 1.2.16，确定性模型替身。不是实际 LLM/MCP 调用，也不是客户生产 Agent 验收。参见 `examples/langgraph-agent` 的 upstream commit、MIT 许可证与适配说明。

API/Worker 镜像不安装 LangGraph；依赖归档由 Worker 当作数据校验并复制到来宾，在隔离子进程中导入。默认 `stdlib-v1` 继续支持 A1。VM 保持 1 CPU、768 MiB、4 GiB，无网卡；MicroVM 模板指纹和 VM 原始基础镜像不改。

## 归档与构建

固定归档服务器位置 `/opt/agent-one-lab/dependencies/langgraph-v1.zip`，只读 0444；目录 root-owned 0755。容器只读挂载到 `/opt/agent-one-dependencies`。摘要以 `provider/dependency_profiles.json` 为准；归档约 13 MiB，解包约 49 MiB，共 1557 个文件。

锁文件 `deploy/p45a2/requirements.lock` 固定全部 38 项 wheel 版本/SHA256；构建时逐一对照 PyPI 官方 release JSON，许可证保留在 vendor 的 dist-info 中。首次解析与正式锁定重建的归档摘要一致，证据 `evidence/p45a2/locked-rebuild.log`。

在服务器给一个全新的构建目录运行：

```sh
cd /opt/agent-one-lab
bash deploy/p45a2/build.sh /opt/agent-one-lab/build/new-langgraph-check
```

构建器镜像固定为现有 `agentone-provider-lab:51dd3fc789f6d09e`，不依赖当前 Provider 版本。必须保留该构建镜像、锁文件、wheel 缓存或固定 ZIP，才能离线重建/恢复。正式安装阶段 `--network none --no-index --require-hashes`，不运行 sdist/setup.py；输出目录已存在则拒绝，防止混入旧包。重建若摘要不同，不可覆盖在用 profile。

Docker 构建上下文排除 `build`、`dependencies` 和 `backups`。原始依赖 ZIP 本地保存于工作区 dependencies，Git 忽略；它不含用户代码或凭据。

## 产品 API

创建 Agent Version 时添加：

```json
{"dependency_profile":"langgraph-v1","source_b64":"...","sha256":"..."}
```

protocol 仍为 `agentone-python-v1`，代码仍 <=30000 字节。Version 绑定 profile 和归档摘要，执行引用和结果 Artifact 标注 `model_mode=deterministic_stub`。不允许用户提供下载 URL、pip 参数或归档路径。

构建并上传引用资产：`examples/langgraph-agent/agent.py`。Agent Loop 保留官方 Graph API 的节点/条件边结构，平台只负责启动契约；消息与工具从对应的 langchain-core API 导入。日志/结果严格区分模拟模型；无需模型凭据。

## 传输、失败与资源

先实测 CPython 3.12/Linux/x86_64/glibc ABI；每块最多 24000 字节，目标固定 `/workspace/dependency.zip`，每块校验偏移。响应不确定不重放；完整归档 SHA 和长度确认后，才在来宾 `/workspace/vendor` 解包。拒绝越界、链接、重复条目、超额解包；不执行安装脚本。

长初始化产生 `DEPENDENCY_PROGRESS` 和 `DEPENDENCY_READY` 事件；资源租约仍占用。循环检查取消、停止、租约截止并更新 Worker 心跳。Archive 上限 24 MiB、解包总量 96 MiB、文件数 6000。依赖属运维代码供给，不计入用户 Workspace 的 128000 字节快照额度，但仍消耗该沙箱磁盘/内存。

ABI、hash、依赖不存在或传输错误均失败并按原租约回收，不改到 stdlib 环境继续。依赖准备时间不计入 Agent 业务执行 timeout，但包含在 600 秒 Runtime Lease 内。既有取消、超时、清理失败占用语义保持。

## 验证与恢复

```sh
python3 -m unittest discover -s tests -p '*core.py'
PYTHONPATH=. python3 validation/p45a2_acceptance.py
python3 validation/p45a2_legacy_agent_retry.py
```

验收会在 VM/MicroVM 执行同一版本；取消真实分块传输；验证带框架依赖的任务超时后未提交；最终删除测试 Workspace 内容。资源记录和源码版本仍保留。不要无限重复消耗测试用户的 Asset/Version 配额。

schema 新增版本 3：以附加表绑定 Version/profile，旧标准库 Version 无行则视为 stdlib，不改变旧请求的幂等摘要。服务器备份 `backups/provider-pre-p45a2.sqlite3`（0600）；A1 环境 `deploy/p1/.env.p45a1-baseline`。

旧 A1 代码不理解 profile：回退前停止新调用、清理全部活动/排队框架任务；不可直接在旧版本上重新开放已有 LangGraph Revision 的调用。需要完整回到 A1 时先独立归档 A2 新数据，选择一致的数据库/产物恢复点；恢复旧数据库会丢失之后的数据，不能只替换镜像就当作完整恢复。通常优先修复前进，不在此阶段自动执行数据回退。
