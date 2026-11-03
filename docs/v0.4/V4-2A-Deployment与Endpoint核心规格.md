# V4-2A Deployment与稳定Endpoint核心

2026-10-29。继续按staged-product-delivery增量交付。V4-1本地验收完成，生产仍v0.3/schema18。

## 用户行为和边界

作者将自己的ONLINE正式发布（配置式或BYO）部署为私有服务，取得固定Endpoint路径。服务固定Agent、发布版本与配置摘要；更新/回退仅可选择同一Agent的另一个ONLINE正式发布，追加不可变部署代次。无需新建公开凭据，调用继续使用已有owner范围Bearer身份及invoke授权；管理需要publish。管理员不获得其他owner的内容权限。调试发布不作为服务目标。

新会话固定创建时的部署代次和发布版本。切换目标后，仅新会话使用新版本；旧会话可通过同一Endpoint继续旧版本，前提是旧发布与Agent仍允许调用。回退是显式选择旧发布，形成新的代次，不改写历史。禁止将同owner的任意已有会话挂入Endpoint或跨服务续用。

Endpoint分两步：POST创建会话（不执行任务），POST指定会话的turns提交任务；GET会话查询状态/消息和当前工作区修订（after_seq游标读取后续消息），执行结果按现有异步任务收集。客户端提供会话/工作区预期修订，保留并发冲突语义。创建会话/提交均有幂等键。连接中断确认原键；任务受理不是执行成功。

服务停用阻止经该Endpoint创建会话和新轮次，不取消在途任务，不下线Agent或原发布，不声称封禁原有v2私有调用入口。恢复服务仍需通过原发布/能力/运行准入；ENABLED仅表示服务接入开关，不表示VM常驻或Provider健康。每owner最多16部署，每部署最多32目标代次，历史计入配额。此增量无扩缩容、常驻副本、流量拆分、跨owner分享/组织IAM或新模型路由。

## 技术契约

schema20新增deployments、deployment_generations、deployment_conversations，后两者记录不可变目标与会话来源；既有表不重写。目标摘要覆盖publication_id、product_id、version_id、snapshot、policy和Harness binding摘要，排除可变上线状态；读取历史/调用核对摘要。定义修订CAS与幂等操作沿用Products.mutation；创建会话+来源绑定、提交轮次+受理回执均在一个SQLite事务内提交，内部键对部署/代次/外部键做SHA256派生。

固定API：/agentone/v4/deployments，创建/列表/详情/代次列表、/{id}/targets切换、/{id}/status启停。Endpoint为/agentone/v4/endpoints/{deployment_id}，包含/conversations创建、/conversations/{conversation_id}查询、该会话/turns提交。无通配代理；输入严格字段，owner/凭据/运行配置不可伪造。错误403/404/409/422/429，返回的受理回执不包含源码、提示词或token。会话读取仍按既有私有会话权限返回正文，不扩大授权。

## 验收与后续

2A验证：固定路径/版本、显式切换与回退、旧会话不漂移、停用/撤权/目标下线、跨owner/跨服务/任意会话拒绝、CAS/幂等/128字符键、来源写入失败全回滚、摘要篡改、schema19重复迁移、真实HTTP鉴权/严格字段；复用既有执行完成夹具证明受理、完成和结果查询接通，不能冒充真实VM验收。

2B再实现Console访问层、管理入口和Endpoint体验；2C使用真实运行环境验证服务调用、升级/回退/取消清理，之后进入整版发布门禁。2A通过不等于V4-2或整版v0.4完成。
