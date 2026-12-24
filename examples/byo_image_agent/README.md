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


## 运行中凭据换发契约（v71）

平台接管存活 Runtime（例如 Worker 中断后 Reconciler 接管）会把账本
Job 的 fence 递增。旧数据凭据随后被 API 以 `409` /
`{"error":"job fence has changed"}` 明确拒绝，旧凭据也不能再调用
`/api/data/token` 续签或通过任何接口换领新 fence。

兼容客户端应遵守以下契约：

- 平台仅在为 `byo_image_turn` 创建的 Pod 上挂载只读可选 Secret，并设置
  `AGENTONE_RECOVERY_TOKEN_FILE`（默认 `/var/run/agentone-recovery/token`）。
  文件可能稍后才出现，内容可能是纯 token 字符串或
  `{"fence": N, "job_id": "...", "token": "..."}` JSON；读取后只保留与当前
  job 匹配的凭据。
- 只有收到明确的 `409 job fence has changed` 才进入有界等待（建议 150 秒），
  每秒重新读取该文件；遇到与已尝试集合不同的新凭据时，只重发被拒绝的那一次
  请求。连续接管可能先出现中间 fence 的凭据，该凭据仍被 409 拒绝后应继续等待
  更高 fence 的凭据，直到成功或等待窗口结束。
- 任何已成功（2xx）的请求不得重发，也不得在重试时重新执行已成功提交之后的工作；
  完成请求成功后应缓存该 turn 的结果，重复的 `/v1/turns` 调用直接返回缓存结果，
  不再次生成模型输出、文件或产物。
- 文件不存在、内容仍被拒绝或等待超时时，客户端必须让本轮安全失败：不要伪造
  成功或继续写产物。旧客户端（不读取该文件、不处理 409）会在旧凭据提交和续签
  处收到 409 并失败，平台 Reconciler 会按既有超时/失败路径收敛并释放运行时。
- 平台任务可在运行中写入新文件，客户端不要缓存“文件不存在”的结论。
