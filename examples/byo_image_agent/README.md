# BYO image Agent（WP3 最小契约）

镜像：`docker.io/agentone/byo-image-agent:wp3-v1`（Container 单运行时）。
这是一个真实 HTTP Agent Loop，不是平台 guest bootstrap：

- 监听 `:8080`；`GET /healthz` 在就绪后返回 200。
- `POST /v1/turns` 接收 `{turn_id,session_id,version_id}`；用工作负载令牌调用
  `/api/runtime/context`、`/api/runtime/model`、`/api/runtime/complete`。
- `POST /v1/turns/<turn_id>/cancel` 设置协作取消标志；平台任务超时/删除 Pod
  仍是最终回收路径。
- 镜像内没有 provider key、平台 DB DSN、宿主凭据或长期 S3 密钥。
- 一轮一个 Pod；Session 连续性来自平台固定版本与历史，不依赖常驻实例。
- 当前仅 Container 支持；Cube/VM 不宣称可直接运行该镜像。

构建（节点）：

```bash
podman build -t docker.io/agentone/byo-image-agent:wp3-v1 -f examples/byo_image_agent/Containerfile examples/byo_image_agent
podman save -o /root/byo-image-agent-wp3-v1.tar docker.io/agentone/byo-image-agent:wp3-v1
ctr -n k8s.io images import /root/byo-image-agent-wp3-v1.tar
```

获取不可变镜像 config digest（Pod imageID 校验用；写入 Agent 草稿）：

```bash
podman inspect --format '{{.Digest}}' docker.io/agentone/byo-image-agent:wp3-v1
```

平台只允许 `AGENTONE_BYO_IMAGE_ALLOW` 中的仓库；版本必须保存 `repo@sha256:...`。
