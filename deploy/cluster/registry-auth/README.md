# Registry TLS + htpasswd（待批准执行）

当前 `agentone-registry` 为 HTTP ClusterIP、无认证；镜像靠 `ctr import` 分发，没有业务从该 registry 拉取。启用 TLS + 基础认证会触发一次 registry Pod 重启，期间仓库不可用（当前无消费者）。

## 变更

1. Secret `registry-tls`（tls.crt/tls.key，自签，SN 含 `agentone-registry.agentone-registry.svc` 与节点 IP）。
2. Secret `registry-auth`（htpasswd，`{SHA}` 行；初始 `agentone` 账号密码仅存节点 `/root/agentone-registry-auth/admin-pass`，600）。
3. Patch Deployment `agentone-registry`：挂载 `/certs`、`/auth`；设置 `REGISTRY_HTTP_TLS_CERTIFICATE/KEY`、`REGISTRY_AUTH=htpasswd`、`REGISTRY_AUTH_HTPASSWD_PATH/REALM`。
4. Service `agentone-registry-node`：NodePort 30500 → 5000。

## 执行

```bash
kubectl apply -f deploy/cluster/registry-auth/service-nodeport.yaml
kubectl -n agentone-registry patch deploy agentone-registry --type strategic --patch-file deploy/cluster/registry-auth/deployment-patch.yaml
kubectl -n agentone-registry rollout status deploy/agentone-registry
```

TLS Secret 与 htpasswd 由 `tests/registry_auth_sync.py tls|apply` 生成/同步（需要集群写权限；API 本身无该命名空间权限）。

## 回退

```bash
kubectl -n agentone-registry apply -f /root/agentone-backups/registry-auth-20261130/deployment.yaml
kubectl -n agentone-registry delete svc agentone-registry-node
```

（备份在首次变更前生成。）

## 验收

- `podman login --tls-verify=false 127.0.0.1:30500 -u agentone --password-stdin`
- 推一个 busybox 探针到 `agentone/<owner8>/smoke:probe`，记录 digest，删本地副本后按 digest 拉回。
- 在镜像目录登记该 digest、扫描、审批，确认 `deployable`。

## 实际执行记录（2026-11-30）

- 容器名为 `registry`（不是 `agentone-registry`）。
- 启用 TLS 后原 HTTP `/v2/` 探针返回 400，已改为 `tcpSocket:5000`。
- htpasswd 的 `{SHA}` 格式在该 registry 登录失败；已改用 bcrypt（`$2b$`，节点 `htpasswd -nbB`）。
- 验收：`podman login` 成功；push busybox 到 `agentone/8aa9d812/smoke:probe`；按 tag 与 registry manifest digest 拉取成功；digest `sha256:5063a6a7…` 已登记目录、扫描并批准。
- 按仓库账号的自动同步仍待 API 所在命名空间的 Secret/Deployment 权限；当前先用静态 admin。
