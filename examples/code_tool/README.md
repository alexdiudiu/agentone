# 固定代码工具镜像（WP3）

镜像：`docker.io/agentone/code-tool:wp3-v1`（Container，受控 Python 执行）。

- 调用方只提交 Python 源码；镜像、解释器、资源上限、安全上下文和超时由平台固定。
- Pod 以 uid/gid 65534 运行，`allowPrivilegeEscalation=false`、`drop ALL`、
  `seccomp=RuntimeDefault`、根文件系统只读，仅 `/tmp` 为 emptyDir。
- 不挂 ServiceAccount、不注入模型/数据库密钥；出站仍受 agent NetworkPolicy
  与统一 egress proxy 约束。
- 每次调用一个 Pod；成功/失败/取消后由 release 循环删除。
- 入口：`POST /api/tools/code`（owner）或 `POST /api/runtime/tools/code`
  （工作负载令牌，需 `tools` 资源）；均返回 job id，随后查询任务结果。

构建与四节点导入：

```bash
podman build -t docker.io/agentone/code-tool:wp3-v1 \
  -f examples/code_tool/Containerfile examples/code_tool
podman save -o /root/code-tool-wp3-v1.tar docker.io/agentone/code-tool:wp3-v1
ctr -n k8s.io images import /root/code-tool-wp3-v1.tar
```

本镜像是受控代码执行环境，不是任意依赖安装环境；Browser 固定镜像尚未提供，
因此 Browser 工具不在本次交付内。
