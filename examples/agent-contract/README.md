# Agent Python contract fixture

这是用于验证启动协议、持久文件与失败边界的独立标准库示例，不是 LangGraph、客户已有 Agent 或真实模型验收。平台 Worker 不导入此模块，上传后仅在独立内核沙箱内执行。

`agent.py` 从 stdin 读取契约上下文，使用其中的 Workspace 路径保存计数，并在 stdout 显式提交 `state.json`。它与 Provider 代码分离，可作为外部接入 Adapter 的格式参考。测试专用 `mode` 用于延迟、非零退出、错误 JSON、越界文件和符号链接验证；产品 API 没有对应故障开关。

本阶段登记文件原始字节的 SHA256；服务端不重新编码源码。运行环境只提供标准库，不能把导入第三方库失败标成框架不兼容。LangGraph 接入需要单独的固定依赖环境和真实模型/能力通道验收。
