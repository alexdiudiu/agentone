> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# Agent One 局域网体验工作台

> 这里保留P5A1初版运行记录。当前已加入可信Container，最新运行说明见 ../p5a11/README.md，体验指南见 ../../docs/P5A1.1-体验指南.md。

固定 LAN 地址 `http://192.168.12.215:18180/console`，服务 `agentone-console-lab.service`。仅预置 LangGraph Agent；Provider 保持 127.0.0.1:18100，镜像/数据库 schema 均不升级。可信 LAN HTTP 实验，不开放公网。VM 1CPU/768MiB/4GiB，MicroVM 原固定模板；guest 网络与秘密隔离不变。

## 首次安装与更新

源码放 `/opt/agent-one-lab`。首次安装由 root 执行 `python3 deploy/p5a1/seed.py`，先在线备份 `/var/lib/agent-one-lab/provider.sqlite3` 到私有 backups，再复用现有 Asset 建立 Version/Workspace/Memory/Session 和两条 Revision。user-a 的 Asset 已达8/8，Revision30/32；本预置只增加版本，保留既有数据。**正常更新不运行 seed，也不删除 console.json**，防止意外重建体验状态。首次脚本中途失败时先核对已创建资源，禁止盲目重跑。

```
docker compose -f deploy/p5a1/compose.yaml build
docker compose -f deploy/p5a1/compose.yaml up -d --no-build
```

首次 systemd 安装：将 agentone-console-lab.service 复制到 /etc/systemd/system，daemon-reload，enable --now。控制台更新/重启只撤销网页登录，不取消 Provider 中的任务；重新登录后恢复最近执行。

MCP 冷启动在 Worker 原0.5CPU限额时约5秒，触发既有5秒调用截止。P5A1将 Worker 限额调到1CPU，连续3次约2.456秒；没有放宽超时或增加自动重试。已对运行容器 `docker update --cpus 1 agentone-provider-lab-worker-1`，deploy/p1/compose.yaml 新增默认 `PROVIDER_WORKER_CPUS=1.0`。运行并发1/调度预算3CPU3072MiB不变。若需回退配置，等待所有任务/租约结束后再降低 Worker CPU；可能重新出现冷启动超时。

## 凭据与回退

`/etc/agent-one-lab/console.json` root:10001/0440，包含固定资源引用和 PBKDF2访问码摘要。原 `/etc/agent-one-lab/users.json` 10001:10001/0600，只读挂载供 BFF 在服务器使用；模型配置不挂载。专用体验码仅 root 私有 `/etc/agent-one-lab/console-access-code` 0600保存用于交接。浏览器仅有 HttpOnly/SameSite cookie8小时。若轮换访问码，operator 更新摘要并重启控制台撤销原会话，勿改模型秘密。

回退网页：`systemctl stop agentone-console-lab.service`，18180停止服务，不删除体验资源/历史，不回退数据库、不重启 Provider。使用记录中的旧镜像 digest 可恢复先前网页；Provider 镜像固定 `agentone-provider-lab:4a2271586c73a718`。状态和用户数据仍在原服务，禁止用旧数据库覆盖当前数据。

## 验证

`test_boundary.py` 只测独立 BFF 契约和边界，不发真实任务；用体验码经 stdin 传入（不输出）：

```
docker run -i --rm --network host --read-only --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 -e PYTHONPATH=/app -v /opt/agent-one-lab/deploy/p5a1:/checks:ro -v /etc/agent-one-lab/users.json:/run/secrets/users.json:ro -v /etc/agent-one-lab/console.json:/run/secrets/console.json:ro --entrypoint python agentone-console-lab:p5a1 /checks/test_boundary.py < /etc/agent-one-lab/console-access-code
```

限速用例最后执行，之后一分钟不要重复登录测试；已登录浏览器可继续使用。真实模型/VM/MicroVM另用网页验收。静态资源/响应使用 textContent/CSP，不运行模型返回HTML。

已知限制：一个实验成员共享一个预置Session；最多显示该Session前100条中的最近20条（达到上限需operator规划新体验资源）。Workspace最多64快照，每次成功消耗一次，不能无限体验。Memory是KV持久化验证，不是自动语义记忆；Session是执行关联，不是聊天上下文自动注入。任务幂等确认仅保留在当前浏览器tab的sessionStorage，不存登录凭据；关闭tab后的未知提交应先看历史，避免盲目重发。
