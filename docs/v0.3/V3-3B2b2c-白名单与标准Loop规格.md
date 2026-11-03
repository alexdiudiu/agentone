# V3-3B2b2c 白名单与标准Loop

2026-10-27。依赖真实BYO公网链与浏览器级重定向/子资源拒绝验收。

## C1 最小交付

发布时显式配置1–8个准确ASCII DNS主机名，只允许HTTPS/443，无通配符、IP字面量、凭据、fragment或客户端代理地址。白名单排序规范化，加入publication_harness的managed binding及摘要；草稿修改只影响新发布，旧发布/会话/执行不跟随草稿变化。未声明Browser、旧固定实现或不支持该策略契约的实现不得附加白名单。

新候选实现`browser-managed-https-v1`、模板`browser-chromium-https-policy-v1`，网络分类restricted，固定2CPU/832MiB。既有离线/固定站点实现及令牌保持语义；不把旧令牌转为任意URL。生产目录仍planned，IMPLEMENTATIONS不自动登记。

host只从已验证的不可变binding向分配器/工具适配器传递policy，guest请求不能传policy/owner/resource_id。创建前将规范policy写入host私有复合journal，代理使用该白名单；导航/提取在缓存返回前验证当前授权及journal一致性。恢复清理不依赖重新读取草稿或用户权限。

确定的白名单拒绝在任何导航之前记录FAILED/BROWSER_POLICY_DENIED并消费seq，可返回工具错误后继续下一序号；真实传输结果未知仍停止后续调用、不重发。不得为“让模型恢复”而把未知动作误标成确定失败。

标准Loop新增browser_navigate(url)、browser_extract()两个精确模式工具。仅当Harness声明对应操作时提供模型schema；首次使用时分配Browser，后续复用，全部共享24次capability序号和既有8次工具预算。模型URL先做协议/类型限制，host再按冻结白名单/DNS/IP逐次验证；不存在任意工具名或任意脚本路径。

提取返回模型时显式有界截取并标记truncated，不能把整个8KiB页面送入2KiB工具结果上限。页面文本是非可信工具数据，不改变执行授权。未绑定Harness的旧模型调用不能补入Browser工具。旧publication数据保留，runtime摘要变化按现有策略fail closed；未实现历史runtime归档前不承诺旧v0.3候选可执行，线上v0.2镜像不变。

## 验证与退出

先完成发布策略规范化/不可变/撤权/缓存拒绝、来宾伪造策略拒绝、标准Loop按声明提供schema、延迟分配/工具结果限额/错误处理的本地测试；使用脚本化模型响应执行平台Loop，模型调用数记录为0真实供应商请求，不冒充实模型验收。

再用真实VM BYO通过新策略实现访问固定example.com，验证发布到代理白名单传递、HTTP200/Memory/Workspace/取消和资源清零。C1不涉及可视入口、不部署或增加模型供应商调用。之后C2接标准Loop真实运行及能力目录/UI，单独满足发布门槛。
