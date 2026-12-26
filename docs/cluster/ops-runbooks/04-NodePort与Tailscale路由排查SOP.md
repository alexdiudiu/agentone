# 04 NodePort 与 Tailscale 路由排查 SOP

- 文档版本：v1.0
- 更新日期：2026-12-26
- 适用范围：AgentOne 生产/预览 NodePort 入口（30088/30091）及 Tailscale 访问链路
- 维护角色：平台运维负责人
- 密级：内部运维资料（已脱敏，不含密码、Token、DSN、kubeconfig）

## 1. 背景与入口

- 生产控制台/API：`http://<节点IP>:30088/`（常用 `http://172.16.3.14:30088/`）
- 预览控制台/API：`http://<节点IP>:30091/`（常用 `http://172.16.3.14:30091/`）
- 出口代理 NodePort：31280
- 对应 Service（namespace `agentone-system`）：`agentone-api`（80→30088）、`agentone-preview-api`（80→30091）、`agentone-egress-proxy`（3128→31280）。

历史已知问题：在 ebn0003（172.16.3.14）上，Calico 的 fwmark 策略路由规则（`fwmark 0x80000/...` 依次 `lookup main/default/unreachable`）优先于 Tailscale 的 CGNAT 目的地址规则，导致从 PC 经 Tailscale 访问节点 NodePort 时丢包/不可达，而集群内部 Service 正常。修复方式是在 ebn0003 增加持久化策略规则 **pref 5200：`to 100.64.0.0/10 lookup 52`**，插在 Calico fwmark 规则之前；该规则由 systemd 单元 `agentone-tailscale-route-fix.service` 持久化，已 enable。

## 2. 故障现象与初步判断

### 2.1 典型现象
- 集群内 Pod/节点 curl 正常，但 PC 浏览器/curl 访问 `172.16.3.14:30088` 或 `:30091` 超时；
- 或换节点 IP（172.16.3.11/12/15）访问相同 NodePort 也异常，或仅 .14 异常；
- 生产 API/预览 API Pod Ready、`/ready` 在节点本机返回 200。

### 2.2 先分清三层
1. **应用/Pod 层**：Pod 是否 Ready、Service selector 是否匹配、Endpoints 是否为空、Ingress/nginx 不需要（这里用 NodePort）；
2. **kube-proxy/NodePort 层**：节点上 30088/30091 是否监听/转发，本机 curl 是否 200；
3. **主机/Tailscale 路由层**：PC 访问路径、`ip rule` 顺序、Tailscale 路由表、代理环境变量。

## 3. 只读排查步骤（按顺序）

### 3.1 检查 Service、Endpoints 与 Pod（节点/集群只读）
```bash
kubectl -n agentone-system get svc agentone-api agentone-preview-api -o wide
kubectl -n agentone-system get endpoints agentone-api agentone-preview-api
kubectl -n agentone-system get pods -l app=agentone-api -o wide
kubectl -n agentone-system get pods -l app=agentone-preview-api -o wide
```
判断：
- Service 端口 80→30088/30091 正确；
- Endpoints 有 Ready 地址且对应 Pod Ready（生产 API 2 个、预览 API 1 个）；
- 若 Endpoints 为空或 Pod 不 Ready：按《05-日常巡检与常见告警处置手册》处理 Pod/应用层，不要先改路由。

### 3.2 节点本机验证 NodePort
```bash
curl --noproxy '*' -sS -o /dev/null -w '%{http_code}\n' http://172.16.3.14:30088/ready
curl --noproxy '*' -sS -o /dev/null -w '%{http_code}\n' http://172.16.3.14:30091/ready
# 也可在节点上验证本机监听/连通性（如 ss/curl）
```
注意：终端环境可能配置 HTTP_PROXY，务必用 `--noproxy '*'` 排除代理干扰。
- 节点本机也失败（且所有节点都失败）→ 优先检查 Service/Endpoints/Pod/API 服务健康；
- 节点本机成功、PC 经 Tailscale 失败 → 进入 3.3 路由检查。

### 3.3 检查 Tailscale/策略路由（重点在 ebn0003）
```bash
systemctl is-enabled agentone-tailscale-route-fix.service
systemctl status agentone-tailscale-route-fix.service --no-pager -l
systemctl cat agentone-tailscale-route-fix.service
ip rule show
ip route show table 52
```
正常判定：
- `agentone-tailscale-route-fix.service` 为 `enabled` 且 active (exited)；
- `ip rule show` 中存在且**位于 fwmark 0x80000 规则之前**：
  `5200: from all to 100.64.0.0/10 lookup 52`
- `ip route show table 52` 有 `tailscale0` 相关路由（如 `100.x.x.x dev tailscale0`）；
- 若缺少 pref 5200 规则，则 Tailscale CGNAT 目的地址可能命中 Calico 的 `fwmark 0x80000 ... unreachable` 规则，造成 NodePort 不可达。

### 3.4 PC/客户端侧检查
- 确认本机已连接 Tailscale 且能到达节点地址（如 `tailscale status`/路由）；
- 优先用 `curl --noproxy '*' -v http://172.16.3.14:30088/ready` 排除代理/浏览器缓存；
- 检查浏览器是否被 HTTP 代理/VPN 接管；可用另一节点 IP 对照；
- 如果 PC 本机直接访问裸 IP 不通而节点内部正常，记录源 IP/路由/抓包证据后升级网络负责人。

## 4. 修复与验证

### 4.1 应用/Pod 异常
按《05-日常巡检与常见告警处置手册》查看 Deployment/Pod 状态、Events、日志、数据库/模型依赖；如需重启/回滚，按《02-生产发布与回滚SOP》审批执行。

### 4.2 策略路由规则缺失
仅在授权变更窗口内执行：
1. 确认 `agentone-tailscale-route-fix.service` 存在且 enabled；
2. 可重启该持久化单元使其幂等补回规则：
   `systemctl restart agentone-tailscale-route-fix.service`
   （单元实际执行：若不存在 `to 100.64.0.0/10 lookup 52`，则 `ip rule add pref 5200 to 100.64.0.0/10 lookup 52`）；
3. 验证 `ip rule show` 中 pref 5200 存在且在 Calico fwmark 规则之前；
4. 从 PC 访问 `http://172.16.3.14:30088/ready` 与 `30091/ready`，连续 5 次均 200；
5. 重启/网络重载后再次检查规则是否自动恢复（持久化验证）。

### 4.3 修复后完整验证
- 生产 `/health`、`/ready`、`/`、`/next/` 200；预览 `/ready` 200；
- 浏览器可正常打开生产/预览控制台登录页；
- 生产/预览 Pod 仍全 Ready；`active_jobs=0`、`active_turns=0`（如仅做路由修复不应影响业务）；
- 记录修复时间、节点、规则输出与验证结果。

## 5. 安全与禁止事项

- 禁止 `ip rule flush`、`ip route flush table 52`、清空/重启 Calico 路由规则或改动共享网络命名空间；
- 禁止在故障未定位前重启节点、删除 Pod、改 Service/NodePort 端口；
- 禁止直接编辑 kube-proxy/iptables 绕过服务层；优先 Service/Endpoints 与既定 systemd 持久化单元；
- 任何网络规则变更需变更授权并留存前后 `ip rule`/`ip route` 输出；不要影响其它业务（gpustack、k8s-vms 等）网络；
- 若 .14 之外的节点也存在类似路由冲突，需先保留证据并评估全集群方案，不逐节点随意添加规则。

## 6. 故障速查表

| 现象 | 优先检查 | 处理方向 |
|---|---|---|
| 节点本机 30088/30091 非 200 | Pod/Service/Endpoints、API 日志、数据库 | 应用层故障，按 05/02 处理 |
| 节点本机 200，PC 访问超时 | `ip rule show` 是否有 pref 5200；Tailscale 状态；代理变量 | 授权后重启持久化单元/补规则；先排除 HTTP_PROXY |
| Service 有 NodePort 但 Endpoints 空 | Pod Ready/Label/selector | 修复 Pod/工作负载，不先改网络 |
| 部分客户端可访问、部分不行 | 客户端代理/VPN/路由、Tailscale ACL | 客户端侧排查，保留证据 |
| 节点重启后再次不可达 | `systemctl is-enabled` 与规则是否存在 | 检查持久化单元，不要只手工加一次性规则 |

## 7. 参考文档

- 《01-集群拓扑与组件清单》
- 《02-生产发布与回滚SOP》
- 《05-日常巡检与常见告警处置手册》
