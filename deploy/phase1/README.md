# 当前 AgentOne 平台部署

## 当前发布（2026-12-04）

生产与预览均为 `v59-release-20261204-02`，完整镜像摘要与验收见 [v59 正式发布](../../docs/cluster/v59-正式发布-20261204.md)。API/Worker/Reconciler 及 `AGENTONE_AGENT_IMAGE` 已统一到已验摘要，安装模板已同步；线上配置仍须定向变更，不整份覆盖现网 Secret/配置。构建来源见 [源码摘要清单](v59-release-20261204.json)。下文历史流程示例不可原样当作本次发布命令。

`phase1` 为保留的路径名；本目录已承载 Batch A 平台，不表示仅支持 P1。
历史 v41 发布见 [统一发布记录](../../docs/cluster/v41-Tab与生命周期统一部署-2026-11-23.md)。下文 v32 命令是历史流程示例，后续构建必须替换为未发布的新 tag。构建必须显式指定新版本，已部署 tag 不得复用。
本文是人工操作说明，不是可直接整段重跑的自动脚本。基础设施与网络分别见
`deploy/cluster/README.md` 和 `deploy/phase3/README.md`；不要递归 apply deploy 目录。

安装模板 `platform.yaml` / `preview-backend.yaml` 的平台镜像与 `AGENTONE_AGENT_IMAGE` 已固定到当前验收摘要。它们不是现场完整配置快照；升级按发布记录定向变更并保留现有配置/Secret，不直接整份覆盖。

## Batch A 历史部署顺序（2026-11-21）

Batch A 使用同一镜像承载 api/worker/reconciler，控制台入口改为 `/`（`/legacy` 保留旧任务页）。

```bash
# 0. 部署前备份（旧 Deployment/ConfigMap、镜像引用、PostgreSQL custom dump、回退说明）
./deploy/phase1/backup-before-batch-a.sh

# 1. 构建并分发（在任一节点；其余节点导入同一个 tar）
cd /root/agentone-build
./deploy/phase1/build-image.sh agentone/phase1:batch-a-v32
# 构建节点也统一 tag（podman 本地可能是 localhost/...）
ctr -n k8s.io images tag localhost/agentone/phase1:batch-a-v32 \
  docker.io/agentone/phase1:batch-a-v32 2>/dev/null || true
# 其余节点：
ctr -n k8s.io images import /root/agentone_phase1_batch-a-v32.tar
ctr -n k8s.io images tag localhost/agentone/phase1:batch-a-v32 \
  docker.io/agentone/phase1:batch-a-v32
# 在控制节点验证每个节点都能本地运行该不可变 tag（不拉取 registry）
./deploy/phase1/verify-image.sh agentone/phase1:batch-a-v32

# 2. 命名空间/ConfigMap/Deployment（先把命名空间建出来）
kubectl apply -f deploy/phase1/platform.yaml

# 3. 数据库/管理员令牌与真实模型凭据（只进 Secret，不打印、不入库、不提交）
./deploy/phase1/create-secrets.sh
AGENTONE_MODEL_BASE_URL=https://<anthropic-compatible-base> \
AGENTONE_MODEL_NAME=<model> \
AGENTONE_MODEL_KEY=<key> \
./deploy/phase1/create-model-secret.sh

# 4. 让 Pod 读取新 Secret 并等待就绪
kubectl -n agentone-system rollout restart deploy/agentone-api \
  deploy/agentone-worker deploy/agentone-reconciler
kubectl -n agentone-system rollout status deploy/agentone-api
```

入口优先 `http://172.16.3.14:30088/`，备用 `.15`；`.11` 偶发超时仍待定位。
管理员令牌在节点
`/root/agentone-phase1/admin-token`（0600）。

验收：

```bash
# 先做运行时预检（不需要模型）：Python、csv/decimal/json/urllib、Workspace
AGENTONE_ADMIN_TOKEN_FILE=/root/agentone-phase1/admin-token \
  ./tests/batch_a_accept.py --base-url http://172.16.3.14:30088 \
  --runtimes container,cube,vm --preflight-only

# 再跑完整验收（需要真实模型）
AGENTONE_ADMIN_TOKEN_FILE=/root/agentone-phase1/admin-token \
  ./tests/batch_a_accept.py --base-url http://172.16.3.14:30088 \
  --evidence evidence/batch-a/2026-11-21/batch-a-acceptance.json

# 独立测试库的 PostgreSQL 集成测试（在控制节点执行）
./tests/run_batch_a_pg_tests.sh
```

`--runtimes container` 可缩短为单运行时；完整验收使用默认的
`container,cube,vm`。

真实浏览器验收（在工作站执行；admin token 只经环境变量传入，不落盘）：

```bash
TOKEN=$(ssh root@172.16.3.14 'cat /root/agentone-phase1/admin-token')
AGENTONE_ADMIN_TOKEN="$TOKEN" node tests/batch_a_browser_accept.js
```

测试账户可安全领取：

```bash
./deploy/phase1/create-trial-accounts.sh
ssh root@172.16.3.14 'cat /root/agentone-phase1/trial-accounts.json'  # 仅你自己的终端显示
```

microVM 仅通过统一代理出网，不承诺 VPC 二层与 guest
本地 DNS，控制台会显示该限制。

> 验收脚本会创建两个 developer 账户、测试 Agent/会话与 20 个配额探针版本；当前没有删除用户 API，测试数据需现场记录或后续清理。

## 构建与部署规则

构建、分发、Secret 和部署使用上面同一流程，不再保留旧 v15/v6 示例。
构建脚本输出本次镜像 tar 的实际路径；分发时以该输出为准。
脚本只在构建节点导入镜像，其余节点仍需导入并验证。
下一版本需同步检查平台 Deployment 与 `AGENTONE_AGENT_IMAGE`，网络控制器/netd
使用独立版本，不因平台升级而自动更换。

使用 `create-model-secret.sh` 前先检查既有 Secret；`--force` 只用于明确授权的轮换。
文中的 `batch-a-v32` 是交付示例，不是允许用新代码重建并覆盖 v12 的指令。

## 回滚

Batch A 的 schema 变更是增量的（新表/列/索引，旧镜像可忽略）。回退优先恢复
`backup-before-batch-a.sh` 保存的旧 Deployment/ConfigMap 与镜像 tag；数据库
`agentone.dump` 只恢复到新库验证后再显式切换 DSN，不在原库就地覆盖。

```bash
# 按备份目录中的 rollback.md 执行，例如：
kubectl apply -f /root/agentone-backups/<timestamp>/cluster/agentone-deployments.yaml
kubectl apply -f /root/agentone-backups/<timestamp>/cluster/agentone-configmaps.yaml
```

彻底移除平台（不影响 Cube/Ceph；账本与平台表保留在 `agentone` 库）：

```bash
kubectl delete -f deploy/phase1/platform.yaml
```

## 注意

- 平台与任务 Pod 需要容忍 `control-plane` 与 `cube.tencent.com/control` 污点，否则只能落到 hci0001。
- microVM 依赖 `cube-proxy` 的 NodePort（30080）与 `cube-api`；改动 Cube 版本后需复核这两个入口。
- 数据库单实例；投产前需 P4 的可用性与备份方案。
- Batch A 的 `agentone-model` Secret 是可选引用：未配置时 API 可启动，但 Turn 调用模型会返回 503，控制台显示未配置。
- 模型凭据只由 API 持有；guest 只拿短期工作负载令牌调用 `/api/runtime/model`，镜像与沙箱内没有 provider key。
- 如果 API 不能直连 provider，设置 `AGENTONE_MODEL_PROXY`（默认空）为统一出口代理，并把 provider 域名加入 `agentone-system/agentone-egress-proxy` 的允许列表后 `rollout restart`。

## WP3 本地镜像（BYO / 固定代码工具 / 固定 Browser 工具）

WP3 的 BYO 示例镜像、代码工具镜像与 Browser 工具镜像不需要 registry：在构建节点 `podman build`，
`podman save` 后把 tar 分发到四节点 `ctr -n k8s.io images import`，并统一补
`docker.io/agentone/...` tag。`platform.yaml` 中：

- `AGENTONE_BYO_IMAGE_ALLOW`：只允许列出的 BYO 仓库；Agent Version 另存 sha256
  config digest，Pod Ready 后按 `image_id` 校验。
- `AGENTONE_CODE_TOOL_IMAGE`：固定 `code-tool:wp3-v1`；调用方只提交源码。Browser 工具使用 `browser-tool:wp3-v2`（Chromium 130），目标 allowlist 与动作固定。
- 工具 Pod 需要 `/tmp` emptyDir 和只读根文件系统；Browser 另需 `/dev/shm`，见
  `agentone/runtime.py` 的 `tool_kind=code|browser` 分支。

Browser 工具镜像与 runner 已固定；不得在节点上临时安装浏览器或扩大 allowlist。
