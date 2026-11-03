# V3-3B2b2b 复合Browser运行环境

2026-10-27。依赖B2b2a真实isolated网络验收。本单元将Browser+CONNECT sidecar+独占网络作为一个受管子租约接入既有账本及Reaper；仍为候选，不向普通用户开放。

## 产品范围与验收

主环境与Browser复合环境共同占用执行/平台预算；取消、失败、宿主进程重启不能留下未记账资源，也不能因只删掉浏览器就释放整个环境的容量。第一版候选只允许example.com固定HTTPS公共页面，用于证明运行链；白名单由候选实现固定并纳入实现摘要，不提供任意URL/凭据/脚本接口。可配置发布白名单及目录/UI另行实现。

验收：真实Chromium保留namespace/seccomp内部sandbox，通过受控出口取得Example Domain；固定真实对象账本证明主环境+Browser/sidecar聚合预算；正常清理、取消、部分创建失败、清理失败重试与独立进程重启回收。HTTP、其他主机、私网/元数据及直接出站仍拒绝。重定向/子资源的完整浏览器验收是本阶段后续门槛，不能用单独TLS隧道替代。

## 资源与身份

候选模板`browser-chromium-https-example-v1`为container/browser，CPU=2、内存832MiB：Chromium 1CPU/768MiB，固定Python出口1CPU/64MiB；网络不产生额外计算容器。模板image_digest固定Chromium，出口固定镜像和全部实现/策略文件纳入adapter摘要。父子账本及发布预算直接使用这个总量，不增加schema。

network_policy沿用注册表现有`restricted`分类；具体example.com白名单由不可变profile_ref与adapter摘要固定，不把自定义策略版本名塞进网络分类枚举。原仅直接账本的候选没有覆盖完整模板登记，此处通过真实登记链修正，仍不开放公共目录。

一个capability_resource_leases行代表整个复合环境，backend_instance_id为Chromium ID。host私有目录中按租约保存持久创建记录，包含身份、对象ID、pending步骤、READY/closed事实；临时文件fsync+原子rename+目录fsync后，才执行对应Docker操作。不存URL、正文、凭据。网络及出口使用固定派生名和租约标签，恢复时逐对象核对标签/ID；journal不挂载到来宾。

创建领取和预算预留在既有DB事务完成，再持有跨进程租约文件锁创建网络、出口、连接外网、启动出口、创建/启动Browser并验证sandbox。每次Docker修改前写pending，收到成功或明确HTTP错误响应后持久记录该调用已结束；超时/传输未知保留pending。journal存在则拒绝再次create。配置错误或READY检查失败也不绕过账本，由Reaper回收。

没有journal、损坏journal、未知pending或文件锁被占用时不能证明创建结束，保留容量并返回不确定；不以“一瞬间没找到对象”自动释放。不承诺所有传输未知都会自动收敛，必要时需管理员获得调用结束事实后再处理。

## 网络与工具

沿用B2b2a的internal+isolated/IPv6关闭/逐接口转发0。Browser仅一个网络、DNS上游为自身loopback；固定IP CONNECT出口仅接受Browser/32。Chrome强制代理、取消loopback绕过、禁用QUIC/非代理WebRTC，TLS仍验证原站点证书；不加忽略证书或关闭sandbox参数。

候选command只允许ready/inspect/固定导航/有界提取/shutdown。公共工具网关暂保留原离线实现，新的候选固定导航不悄悄改变既有发布行为。接入主Agent/标准Loop前需另验URL声明与工具契约。

## 回收与恢复

先获取同一租约锁并读取完整journal，pending非空则拒绝假定结束。逐个验证对象身份；Browser先固定shutdown并等待退出，出口正常stop后删除，最后删除无endpoint的独占网桥。任何一个删除失败/身份冲突/网络仍存在，Reaper继续CLEANUP_FAILED并占预算；后续仅重试回收，不补建对象。

三个对象均确认不存在且journal证明没有在途创建，才写closed并返回absent+creation_settled。新进程使用同一私有持久目录与租约ID回收，不依赖进程内变量。未知状态没有生成第二套对象的路径。

真实验证使用独立候选DB与维护锁，线上空闲Worker临时暂停；候选清理未证实则保留维护状态。原线上v0.2/schema9、既有发布/凭据和Docker全局配置不改。

## B2b2b2 验收补充：浏览器级网络与guest工具链

先用候选专用临时HTTPS夹具验证浏览器行为，再走真实公网主Agent。夹具使用临时CA/服务证书，只导入本次Browser的临时NSS目录；不关闭证书检查、不改宿主或线上信任。代理候选实现只对固定`fixture.agentone.test:443`映射到同容器TLS服务，其他CONNECT仍走原白名单拒绝逻辑。这个明确的测试传输替身不证明公网DNS/IP检查；公网IP检查已有真实CONNECT证据，真实example.com主Agent链另验，不能混为同一个安全结论。

夹具提供合法首页、同源脚本和302端点。正向证明HTTPS证书/JS子资源成功后，验证跨域、私网、元数据及明文HTTP重定向拒绝；图片、脚本、iframe、fetch等非白名单子资源均不能到达目标。记录固定类别的代理拒绝和fixture命中计数，不记URL/正文。校验正向同源脚本执行，避免把所有网络均坏掉误判为策略有效。

工具层保留版本固定的候选目标令牌：离线实现只接受`validation-catalog`，公网复合实现只接受`validation-public-example`；令牌由冻结实现决定，不接受任意URL。旧目标不得默默切换成公网请求。验证目标检查在缓存返回之前，撤权/取消仍逐次生效。

真实VM BYO主Agent通过SDK/mailbox执行acquire、navigate、extract、Memory和Workspace；另验导航后取消无结果/Memory/Workspace提交。标准Loop模型工具映射另立门槛，本单元不增加模型调用授权或冒充实模型链已通过。
