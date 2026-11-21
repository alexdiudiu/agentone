# Batch A 试用说明（2026-11-21）

## 入口

- 控制台：`http://172.16.3.14:30088/`（`172.16.3.15` 同样可用；`172.16.3.11` 的 NodePort 偶发超时，不建议作为入口）。
- 旧任务页：`http://172.16.3.14:30088/legacy`。

## 账户

- 管理员：节点 `ebn0001` 的 `/root/agentone-phase1/admin-token`（0600）。不要贴到聊天、工单或仓库。
- 试用 developer 账户：`/root/agentone-phase1/trial-accounts.json`（0600），包含
  `trial-a-20261121135905`、`trial-b-20261121135905` 的一次性令牌。
  在**你自己的终端**读取：

  ```bash
  ssh root@172.16.3.11 'cat /root/agentone-phase1/trial-accounts.json'
  ```

  读取后建议把令牌保存到本地密码管理器，不要提交到仓库。
- 管理员也可在“管理”页新建账户；令牌只显示一次。

## 建议试用路径

1. 用 developer 令牌登录，Agents → 创建 Container Agent → 编辑。
2. 配置式：填写系统指令，保存草稿，发布为不可变版本，发布（ONLINE），选择“用于部署”，部署。
3. 会话与执行 → 新建会话 → 上传 `data.csv`（≤512KB）→ 发送问题 → 查看回复/执行证据。
4. 工作文件：预览/下载 `report.md`；点“历史”查看并按版本下载。
5. 修改指令 → 发布 v2 → 在服务行切换版本；旧会话保持 v1，新会话用 v2。
6. BYO：编辑 → 载入 BYO 示例 → 保存/发布/部署，上传 CSV 后发送一轮。
7. 管理页查看账户与审计；developer 之间互相看不到 Agent/会话内容。

## 本批限制

- microVM 仅走统一代理出网，不承诺 VPC 二层与 guest 本地 DNS；UI 已提示。
- 单文件 ≤512KB，会话 ≤8MB；单文件最多 100 个版本。
- 单租户、developer/admin 双角色；无 SSO、RBAC、计费、HA/DR。
- 模型为单个服务端连接；所有 owner 共用，按执行计量。
- 旧 provider/console 测试有既有红色基线（5 failed/9 errors），不属于 Batch A。

## 安全提示

- 本轮真实模型 key 已在对话中出现过，验收完成后应轮换，并更新
  `agentone-system/agentone-model` Secret（`create-model-secret.sh --force`）。
- 不要把管理员令牌、developer 令牌或模型 key 写入仓库、截图或工单。
