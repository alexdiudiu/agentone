# Batch B 客户应用参考客户端

链路：浏览器 → 本示例后端 → AgentOne Endpoint。应用凭据和最终用户 HMAC 断言只在示例后端；浏览器只拿到演示 cookie。**演示登录不是生产账户系统**。

## 1. 准备

需要一个已发布、已部署的 Agent，并拿到其 deployment id。然后：

```bash
export AGENTONE_BASE_URL=http://172.16.3.14:30088
export AGENTONE_OWNER_TOKEN=...          # developer/admin token，仅本地 shell
export AGENTONE_DEPLOYMENT_ID=<deployment-id>
export AGENTONE_APP_ENV_FILE=$PWD/customer-app.env
python3 provision.py
```

`customer-app.env`（0600）包含 app id、服务端凭据和 deployment id；token 不会打印。

## 2. 运行

```bash
set -a; . ./customer-app.env; set +a
python3 server.py
```

打开 `http://127.0.0.1:8081/`，用“切换 Alice / 切换 Bob”演示两个最终用户。每个用户：

- 新建 AgentOne 会话；
- 上传 `data.csv`；
- 发送多轮问题；
- 刷新查看 turns / files；
- 下载 report（示例页面提供文件列表；下载路径 `/api/file/report.md`）。

最终用户身份由示例后端用 `X-AgentOne-End-User` + `X-AgentOne-Timestamp` + `X-AgentOne-Signature` 断言；浏览器不能提交任意 user_id。两个应用即使使用相同 user_id 也不会合并，因为 AgentOne 作用域是 `(application_id, end_user_id)`。

## 3. 安全边界

- 应用凭据只在客户后端；不要放进浏览器、前端构建、日志或截图。
- 示例登录仅按 cookie 选择 Alice/Bob，没有密码、注册、会员或支付；生产由客户自己的账户系统负责。
- AgentOne 只负责应用调用授权、最终用户上下文、Session/Workspace/Execution 隔离和 Agent 执行。
- 参考客户端用于演示/验收，不是生产 BFF；生产需加 TLS、真实登录、CSRF/限流/审计。
