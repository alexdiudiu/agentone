# 固定 Browser 工具镜像（WP3）

镜像：`docker.io/agentone/browser-tool:wp3-v2`，基于
`mcr.microsoft.com/playwright/python:v1.48.0-jammy@sha256:6bbd515848db4042068571135979b6ee6d330a794b28e037e3a6ccd7f2abfa26`（Chromium 130.0.6723.31）。

- 平台只接受 `http/https`、端口 80/443、且主机在 `AGENTONE_BROWSER_ALLOW`
  中的目标；runner 再做一次同样校验。
- 动作只有 `inspect`（标题/有界文本）、`screenshot`（PNG）、`pdf`（PDF）。
- 下载只写入 `/tmp/downloads`，每轮清空；结果返回文件元数据和受限的
  base64（≤30KB），Pod 删除后目录不保留。
- 超时由 `BROWSER_TIMEOUT` 控制（默认 45s）；超时 kill 整个进程组。
- 非 root（65534）、只读根文件系统、`/tmp` 与 `/dev/shm` emptyDir、
  `drop ALL`、`RuntimeDefault` seccomp、不挂 ServiceAccount。
- 出口：外部主机经统一 Squid；集群内 `.svc`/`localhost` 直连。
- 未授权目标在平台 API 拒绝，不创建 Pod；runner 也会拒绝。

构建与四节点导入：

```bash
podman build -t docker.io/agentone/browser-tool:wp3-v2 \
  -f examples/browser_tool/Containerfile examples/browser_tool
podman save -o /root/browser-tool-wp3-v2.tar docker.io/agentone/browser-tool:wp3-v2
ctr -n k8s.io images import /root/browser-tool-wp3-v2.tar
```

镜像 config digest 与 Chromium 版本记录在 `BatchB-实施报告.md` 和证据中。
