# V4-1A Harness应用定义与不可变版本

## 产品规格

这里的Harness应用定义是可复用应用制品，与已有standard-loop-v1/byo-python-v2执行协议并存。定义包含名称、说明及现有Agent草稿的模型指令、代码/依赖、能力声明和固定模板选择。用户可保存/更新定义，显式发布不可变版本，再从指定版本创建多个新Agent草稿。创建草稿不发布、不启动执行，也不继承工作文件、历史、会话、长期记忆namespace或任何凭据/授权。

更新定义或新版本不修改旧版本和已创建Agent；新Agent仍需自行准备版本、创建自身长期记忆空间、预检并发布。当前能力目录变更时不能静默升级旧制品配置，必须显式修订后发布新版本。引用模板/服务的实际可用性仍由原发布/准入链检查。

仅owner内私有；平台管理员身份不授予内容读取权。register负责定义/实例化，publish负责发布制品，invoke仍是后续执行独立权限。归档定义阻止新版本/新实例化，保留版本与已有Agent，不级联删除。所有变更幂等且校验当前权限；更新/发布/归档带expected_revision，版本号递增且不可修改。同一未变化定义revision重复发布不生成重复版本。

本增量交付核心领域/API和来源回读，页面属于1B；不增加Deployment、Skills或治理模块，也不改变已部署v0.3服务。

## 技术规格

schema19新增harness_definitions、harness_definition_versions、draft_harness_origins；既有publication_harness继续记录实际执行契约，不重写旧数据。版本保存canonical JSON、内容SHA256、来源定义revision及版本号；来源表在实例化和创建Agent草稿的同一SQLite事务中提交。读取版本和实例化前核验摘要。仅可覆盖新Agent名称，其余修改通过普通草稿编辑显式发生；来源标记记录“从何版本创建”，不冒充草稿一直未修改。

复用Products.mutation、TransactionStore及Drafts.create，严格输入和owner检查。列表不返回代码/指令正文；详情需register授权且属于当前owner。每owner最多16定义，每定义32版本（保留数据配额），列表有界。名称/说明、body字段和发布策略校验；制品不接受namespace_id、owner或宿主连接字段。

HTTP前缀/agentone/v4/harness-definitions，提供创建/列表/详情/更新、发布版本/版本列表/版本详情、实例化及归档。路由采用现有Bearer身份，不自动创建凭据或授权。错误分别为403/404/409/422/429，不导出宿主异常或私有值。

验证：CAS/幂等/并发发布；同版本创建两个草稿且无记忆共享；定义更新后旧版本/草稿不变；私有代码不出现在列表；归档/权限撤销重放；摘要篡改；目录变化拒绝静默迁移；schema18→19重复迁移旧行保留；真实HTTP认证/严格字段与回读。无模型或沙箱调用。
