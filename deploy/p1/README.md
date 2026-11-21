> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P1 Container Provider 部署与恢复

> 本文保留 P1 阶段边界；当前代码已到 P4，安装脚本依赖 VM Broker。当前部署与恢复入口见 [P4 运行说明](../P4-调度与恢复运行说明.md)，VM 细节参见 [P3 运行说明](../P3-VM运行说明.md)。

环境名称：`agentone-lab-single-node`。仅面向 192.168.12.215 内网测试服务器。

## 服务边界

- API：宿主 `127.0.0.1:18100`，不直接暴露局域网。
- Worker：无网络容器，通过 Docker Unix socket 管理本平台标记的任务实例。
- 两服务均使用 UID/GID 10001；Worker 通过宿主 Docker socket 的附加组获得管理能力。
- SQLite WAL、产物与锁文件：`/var/lib/agent-one-lab`。
- 测试身份：`/etc/agent-one-lab/users.json`，首次部署随机生成，不打印、不进入 Git。
- 源码与证据：`/opt/agent-one-lab`。
- Container 固定 Python CSV 工作负载；MicroVM 与 VM 明确返回未接入，不回退。

API 只在本机监听，使用新测试令牌校验身份；不复用 CubeSandbox 控制台账号或旧项目凭据。Docker 管理能力仅属于受信任 Worker，不能授予用户任务或前端。

## 本地检查

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q provider deploy/p1 validation/p1_acceptance.py
```

本地没有测试 Docker 时，三个 Adapter 实测用例跳过，在远程补验。SQLite、幂等、容量、取消与故障补偿测试不依赖第三方包。

## 部署

复制 `provider/`、`deploy/p1/`、`tests/`、`validation/p0/workload/`、`validation/p1_acceptance.py` 和 `.dockerignore` 至远程 `/opt/agent-one-lab`，然后：

```sh
cd /opt/agent-one-lab
bash deploy/p1/install.sh
curl --fail http://127.0.0.1:18100/health
systemctl status agentone-provider-lab.service --no-pager
```

脚本构建固定基础镜像、固定直接依赖的版本化镜像，以内容摘要作为部署标识；传递依赖的实际安装版本保存在镜像 `/app/installed-versions.txt`。完整镜像保留用于复现；当前没有通过包哈希锁住所有传递依赖，重新构建可能得到不同传递版本，不能把源码摘要当作镜像内容哈希。

新部署启动 systemd 单元及 API、Worker 两个容器，不改变 CubeSandbox 的 compose 或 systemd。

## 远程验收

```sh
cd /opt/agent-one-lab
python3 validation/p1_acceptance.py
cd deploy/p1
set -a; . ./.env; set +a
docker run --rm --network none --user 10001:10001 \
  --read-only --tmpfs /tmp:size=32m --cap-drop ALL \
  --security-opt no-new-privileges:true \
  -v /opt/agent-one-lab/tests:/tests:ro "$PROVIDER_IMAGE" \
  python -m unittest discover -s /tests -p test_provider_core.py -v
docker run --rm --network none --user 10001:10001 --group-add "$DOCKER_GID" \
  --read-only --tmpfs /tmp:size=32m --cap-drop ALL \
  --security-opt no-new-privileges:true -e PROVIDER_DOCKER_TESTS=1 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /opt/agent-one-lab/tests:/tests:ro "$PROVIDER_IMAGE" \
  python -m unittest discover -s /tests -p test_adapter_remote.py -v
```

先完成 API 验收再运行 Adapter 实测，避免后者临时容器影响“无遗留实例”的检查。API 验收会对本项目 Worker 执行一次 SIGKILL，随后启动并验证对账，不操作其他产品进程。验收脚本读取服务器测试身份，但证据不包含令牌。

## 查询和诊断

```sh
systemctl status agentone-provider-lab.service --no-pager
journalctl -u agentone-provider-lab.service -n 80 --no-pager
cd /opt/agent-one-lab/deploy/p1
docker compose ps
docker compose logs --tail 80 worker
docker ps -a --filter label=agentone.provider=single-node-p1
```

API OpenAPI：`http://127.0.0.1:18100/openapi.json`。操作任务必须使用测试身份；生产身份、模型凭据和公开服务尚不属于 P1。

## 停止、回滚与备份

1. 停止准入：先停止 API 容器；用本地数据库或管理员接口确认是否仍有活动执行。
2. 等待 Worker 清理当前任务；若强制停止，启动时会将未完成任务标记失败并回收，不会假装续跑成功。
3. `systemctl stop agentone-provider-lab.service` 停止本项目服务；先查询本项目标签确认无任务残留。
4. SQLite 备份使用 `sqlite3.Connection.backup()`，避免仅复制主文件遗漏 WAL；产物目录与备份分开保存，备份后检查可读性。
5. 若需回滚镜像，将 `deploy/p1/.env.previous` 恢复为 `.env`，再 `systemctl start agentone-provider-lab.service`；仅适用于兼容 schema_version=1 的版本。
6. 不删除未知容器，不运行 Docker 全局 prune，不重置 CubeSandbox，也不覆盖旧 Agent Infra 归档。

宿主 Docker 不可用时，租约保持异常并继续占用容量，后端恢复后才确认释放。执行成功与资源释放是两个独立状态。

## 已知阶段限制

- 仅固定可信任务，不支持用户任意 Python、命令、镜像或上传文件。
- 输入文件传入上限 40,000 字节；产物单文件 512 KiB、总量 1 MiB；日志持久化上限 64 KiB。
- 输入/输出安全方法已为后续扩展预留，不提供任意路径的公开文件 API。
- 事件接口采用带游标轮询，未实现 SSE。
- 只有单 Worker、全局容量 1，没有多节点或高可用。
- P1 未实现计划中后续的产物自动保留期回收、模型调用和 Agent One UI。
