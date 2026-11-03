# V3-2A Harness 与版本化能力声明

2026-10-26。依赖 V3-1 的真实运行 Gate。最近子阶段 A1 交付只读目录和声明预检；A2/B 才把声明固定进发布/会话及实际调用路径。A1 不增加数据库 schema，不改变 v0.2 发布 API 或 guest 协议。

## 产品目标

Agent 接入时显式选择标准 Harness 或 BYO Harness，并声明要用的能力。目录公开实现版本、支持操作、Loop 归属和可用性，不能把未来能力作为已接通能力。能力被声明、目录可见或预检通过均不创建授权或运行环境。

标准 Harness `standard-loop-v1` 的 Loop 由平台持有，仅接受 stdlib-v1、external prompt，要求模型能力。BYO `byo-python-v2` 保留用户 Loop，支持当前 stdlib-v1/langgraph-v1 的 v2 会话适配声明；框架内部实现仍由接入者负责，不保证任意程序自动具备多轮能力。

当前可声明实现：Workspace 本地文件、会话 KV Memory、固定模型连接、runtime-docs MCP。长期 Memory、Browser、独立代码执行、远程 MCP 显示为 planned，预检时拒绝选择。配置后的实际权限仍需 V3-2B 解析主体授权、发布上限、Provider/template、凭据与实时策略。

## 声明契约

字段固定为 harness_id、protocol、dependency_profile、catalog_sha256、capabilities。capabilities 为 capability_id/implementation_id/operations 的有界列表，拒绝重复能力、重复操作、未知字段、任意 URL/schema/身份、未实现能力及不受 Harness 支持的操作。

标准 Loop 只声明自身实际实现的文件工具、Memory get/put、runtime_info；BYO 可以声明平台已有的原生 Memory delete 与 workspace_rules MCP，但不会因此得到第二层平台 Loop。工具 schema 和本地工具映射进入目录 hash，目录变化不能悄悄影响已确认声明。预算沿用 v2 的总能力/模型/MCP 上限，标准本地工具上限单独记录，不把 BYO 自己的 Python 操作错误计为平台工具收据。

预检结果明确 binding_state=UNRESOLVED，带规范化声明、目录 hash、声明 hash、Harness 归属、已有原生操作与模型工具描述、预算及 required_permissions。它是后续发布解析的输入，不是可执行授权凭证，guest 不能凭此调用工具。

## API 与权限

- GET `/agentone/v3/harness/catalog`：认证用户可读公开静态目录，不返回凭据或用户内容。
- POST `/agentone/v3/harness/preview`：纯预检，无资源写入或副作用，不需幂等键；需 register，选择模型还需既有模型授权。拒绝过期目录 hash、错误 Harness/协议/依赖、未实现能力及操作越界。

预检中的权限检查只能证明此刻可继续配置；发布、会话创建、准入和逐次调用必须在后续阶段重新检查。Provider 选择和模板真实状态不在 A1 中伪造；预检不能声称运行可用。

## 兼容与验收

提供旧 policy→声明的显式只读适配函数，反映旧会话 Workspace 默认存在、模型 bool、Memory operations 和固定 MCP 工具；不修改旧 policy、不自动迁移记录或分享 Memory。旧标准 Loop 不支持的原生操作需在新接入时明确报不兼容，不能默默删减；旧版本继续旧路径运行。

测试覆盖标准/BYO Loop 归属、目录/工具 schema hash、拒绝重复与扩权、planned 能力拒绝、标准原生操作差异、只读旧策略转换、真实 Bearer/模型撤权及预检无资源写入。A1 通过后继续 A2/B 的发布快照、绑定解析、运行工具收敛及接入 UI；不得把目录预检通过称为 V3-2 整阶段完成。
