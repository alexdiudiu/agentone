# LangGraph Memory 参考资产

基于 ../langgraph-agent 同一固定上游 quickstart（原文及 MIT 许可证见该目录 upstream）。保留 Graph API 工具循环，模型仍为 deterministic_stub。

启动时通过来宾 capability_client.py 读取 counter，真实 add StructuredTool 通过受控通道写入结果。不提交 Workspace 文件；跨 Runtime 的值接续来自服务器 Memory。hold_after_memory_write 是运行中撤销/取消验证窗口（等待 5 秒再写 999），delay_after_write 用于超时验证。拒绝响应保留在 result.memory_writes，不伪装成成功写入。

这里只验证 Memory 通道，不代表 MCP 或真实模型调用。SDK 使用 runpy 加载固定来宾路径，兼容现有隔离启动 -I。
