> 历史单机运行参考：阶段编号与当前集群 P1–P3 不同。当前入口见 [平台部署](phase1/README.md) 与 [集群索引](../docs/cluster/README.md)，勿直接套用旧宿主命令。

# P2 MicroVM 运行与恢复说明

P2 沿用 `deploy/p1/install.sh`、`deploy/p1/compose.yaml` 和原 systemd 单元升级同一个 Provider，不部署第二套数据库。P1 交付记录属于历史版本，当前 Worker 同时管理 Container 与 MicroVM。

## 升级条件

- 已确认所有旧租约 RELEASED，使用 SQLite backup API 保存升级前数据库。
- 本机 CubeAPI 3000、CubeProxy 80 正常，固定模板 READY 且指纹一致。
- `/etc/agent-one-lab/users.json` 保持原测试身份，升级不打印或重建令牌。
- 保留 P1 版本环境文件为 `deploy/p1/.env.p1-baseline`，数据库备份为服务器 `backups/p1-before-p2.sqlite3`。这些文件不进入本地证据或 Git。

Controller Worker 使用 host 网络访问本机 CubeAPI/CubeProxy，用户任务网络策略分别由 Docker 和 CubeSandbox 实施。API 仍只监听 127.0.0.1:18100，不新增公开管理入口。

## 验收入口

```sh
cd /opt/agent-one-lab
python3 validation/p2_acceptance.py
PROVIDER_ACCEPTANCE_OUTPUT=/opt/agent-one-lab/evidence/p2/container-api-regression.json \
  python3 validation/p1_acceptance.py  # Container 回归；VM 继续拒绝
```

`tests/test_cube_remote.py` 需要在带 host 网络、`PROVIDER_CUBE_TESTS=1` 的当前 Provider 镜像中运行，挂载测试源码至 `/tests:ro`，tmpfs `/tmp`。它只创建并删除专用 scope 的测试实例；核心测试与 Docker 边界测试分别运行，避免影响“零实例残留”的判断。

## 创建响应不确定

`/var/lib/agent-one-lab/cube-intents` 保存每次租约的创建意图和确认状态。只有专用 scope 与 lease ID 都匹配的 Cube 实例才会被本平台回收。

如果 POST 响应丢失且查询不到实例，租约维持 CLEANUP_FAILED 并占用全局容量。Worker 不重复 POST，也不会因为一次空列表就宣告释放。后续发现实例时按租约回收。

若长期无法确认，管理员需要先核实 CubeAPI、CubeMaster 和实际节点状态，再做有证据的人工结案。不得直接删掉 intent 或释放容量来绕过未知创建结果。本阶段没有自动判断“永远不会晚到的创建”的机制。

## 回滚

1. 停止新任务准入，让当前 MicroVM 任务完成或取消，并由 P2 Worker 确认资源释放。
2. 检查 MicroVM 租约没有待清理或不确定状态；查询专用 scope 无实例。
3. 停止 Provider systemd 服务。
4. 如需退到 P1，恢复 `.env.p1-baseline`，确认没有 QUEUED/RUNNING 的 MicroVM 执行，才重新启动。
5. P1 不认识 MicroVM，因此禁止在活动或不确定的 MicroVM 租约上直接降级。

SQLite schema_version 仍为 1；P2 通过原有 provider、cpu、memory 字段与新执行 JSON plan 扩展，不改写旧执行。数据库恢复时产物也应匹配对应备份；保留的升级前备份仅用于受控恢复演练，不覆盖现有运行事实。

P2 不修改 CubeSandbox 的安装版本、模板构建或全局服务配置。暂停、快照、跨节点迁移和 Agent One UI 留待后续。
