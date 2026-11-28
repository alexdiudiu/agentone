# agentone-ai 基础设施（Embedder / Qdrant）

> 2026-11-28 归档：这是基础设施安装资产与历史验证记录，不是本次核查得到的现场完整快照。不得按本文整段重放升级；平台发布状态见[正式记录](../../docs/cluster/v43-v46-正式发布-2026-11-28.md)。

新增 `vllm.yaml` 保留 ecm0001 上 Qwen2.5-7B AWQ 的部署定义。原 `namespace.yaml` 配额为 CPU 8 / 内存 16Gi requests，不能同时满足 vLLM 的 CPU 8 / 内存 32Gi requests；原 `networkpolicy.yaml` 仅列向量/Embedding 端口，不包含 vLLM 8000。首次部署或重建前须按实际现场复核配额、网络策略、GPU RuntimeClass 和模型缓存，不能把这些历史清单视作已经对齐的整套恢复包。本次未连接集群或修改配额/网络。

用于 v42 Memory/RAG 的自托管向量能力。**不承载业务权威数据**：原文与记忆记录都在 PostgreSQL，Qdrant 只是可重建的派生索引。

## 组件

| 文件 | 内容 |
|---|---|
| `namespace.yaml` | `agentone-ai` 命名空间与 ResourceQuota |
| `embedder-pvc.yaml` | 5Gi RBD，挂载 Ollama 模型目录 |
| `embedder.yaml` | Ollama 0.5.13，1 副本，Service `agentone-embedder:11434` |
| `qdrant.yaml` | Qdrant v1.12.4，1 副本 + 20Gi RBD，Service `agentone-qdrant:6333` |
| `networkpolicy.yaml` | 仅允许 `agentone-system` 访问 6333/6334/11434 |
| `preload-ollama-models.yaml` | 一次性把 `.11:/root/ollama-pilot/models` 复制进 PVC |

## 首次部署顺序

```bash
kubectl apply -f deploy/ai/namespace.yaml
kubectl apply -f deploy/ai/embedder-pvc.yaml
kubectl apply -f deploy/ai/preload-ollama-models.yaml
kubectl -n agentone-ai wait --for=condition=Succeeded pod/ollama-model-preload --timeout=300s
kubectl -n agentone-ai delete pod ollama-model-preload
kubectl apply -f deploy/ai/embedder.yaml
kubectl apply -f deploy/ai/qdrant.yaml
kubectl apply -f deploy/ai/networkpolicy.yaml
```

`preload-ollama-models.yaml` 使用 hostPath，只能调度到 `ebn0001`；其他节点没有该缓存时会 Pending。模型缓存来自构建节点上预拉取的 `bge-m3`（约 1.2GB）。

## 验证

```bash
kubectl -n agentone-system exec deploy/agentone-api -- \
  python3 -c "import urllib.request;print(urllib.request.urlopen('http://agentone-qdrant.agentone-ai.svc.cluster.local:6333/collections').status)"
```

实测（构建节点 CPU）：bge-m3 1024 维，冷启动约 4.4s，单条热请求约 0.17s，批量 16 条约 0.96s，常驻内存约 2.8GiB。

## 注意

- 单副本、无 HA；检索失败时业务侧降级词法。
- 模型升级必须换 collection 名，不复用旧向量。
- 不要把 Qdrant 暴露为 NodePort。
