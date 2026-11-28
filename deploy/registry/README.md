# agentone-registry（内部镜像仓库，v45 第一块）

状态：**已部署到集群，ClusterIP 5000，未暴露 NodePort**。用于替代当前“podman save + 四节点 ctr import”的手工分发。

## 组件

- `agentone-registry` namespace + ResourceQuota。
- `registry:2.8.3`，1 副本，50Gi RBD PVC（`ceph-rbd`），删除已启用。
- Service `agentone-registry.agentone-registry.svc.cluster.local:5000`（ClusterIP）。

## 验证

```bash
kubectl -n agentone-system exec deploy/agentone-preview-api -c api -- \
  python3 -c "import urllib.request;print(urllib.request.urlopen('http://agentone-registry.agentone-registry.svc.cluster.local:5000/v2/',timeout=10).status)"
```

返回 `200` 即仓库 HTTP API 正常。

> 当前 catalog 里的 `test/busybox:1` 是 push 验证留下的测试镜像；正式使用前可通过 registry GC 或重建 PVC 清理。

## 推送示例（网络可达的构建机）

当前仓库是 HTTP 且无认证，只能在内网使用。构建机推送：

```bash
# 端口转发到本机（不要在管理网直接暴露 NodePort）
kubectl -n agentone-registry port-forward svc/agentone-registry 5000:5000 &

podman tag localhost/agentone/phase1:batch-a-v44b \
  127.0.0.1:5000/agentone/phase1:batch-a-v44b
podman push --tls-verify=false \
  127.0.0.1:5000/agentone/phase1:batch-a-v44b

curl -s http://127.0.0.1:5000/v2/_catalog
```

## 尚未完成（准商用前置）

- 认证：HTTPS + htpasswd/OIDC；当前只靠 ClusterIP 网络隔离。
- 节点 containerd 配置：`registries.yaml` mirror + 凭据，需滚动重启 containerd，单独窗口执行。
- Harbor 化：扫描（Trivy）、签名（cosign）、保留策略、GC、租户配额。
- 镜像契约校验与 admission：入口、健康检查、非 root、只读根、资源上限。
