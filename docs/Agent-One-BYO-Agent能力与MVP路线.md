# Agent One：BYO Agent 能力边界与 MVP 路线

日期：2026-10-21；规划决策：Runtime 验证继续推进，产品 MVP 增补最小 BYO 能力闭环，完整外围平台分期增加。本文件是后续实施依据，不表示所列能力已经部署。

## 定位与当前缺口

Agent One 接入用户已有 Agent 软件资产并提供版本、发布、调用、授权、观察和运营能力；客户保留 Agent Loop 与业务语义。Provider 供给 Runtime、Workspace、Memory、Tools/MCP、模型连接与证据等能力。这个边界与原 `agent infra plane/projects/agentone/me2ai/product-definition.md` 一致。

P1–P3 已证明三类 Runtime 固定可信任务供给；P4 增加调度与恢复。在路线初稿时还没有真正的 Agent Asset/Version、Service Revision、Session、持久 Workspace、Memory 或 MCP gateway。把运行 `/workspace` 临时目录和产物下载命名成“Workspace/Memory 平台”会高估进展。

建议验证两条闭环：基础设施闭环继续按 P4 验收；产品 MVP 必须补齐“注册外部 Agent 版本 → 发布不可变 Revision → 用户调用 → 获得 Runtime → 使用明确授权的能力 → 保存结果与证据 → 再次调用读取保留状态”。

## MVP 取舍

| 能力 | 最小 MVP 纳入 | 延后内容 |
| --- | --- | --- |
| BYO Agent / Service | 一种可复现的 Python Agent 包契约、不可变摘要、entrypoint、输入输出/事件/取消协议；Version → Revision → Execution 关联；不接管客户 Loop | 任意框架自动识别、多语言、任意y自定义镜像、市场、复杂发布策略 |
| Runtime | 三种可选择后端、隔离要求、计划、资源租约、失败与回收事实 | 多节点、迁移、通用快照、弹性伸缩 |
| Workspace / Artifact | 项目/用户归属；有版本的输入清单、每执行临时副本、结果显式提交；再次执行可读取保留文件；额度、删除与路径保护 | 多人实时编辑、Git UI、任意宿主挂载、跨运行时内存态同步 |
| Session / Memory | Session 持久化；一个可选的、有 namespace 和授权的 KV/document memory 绑定；读写、删除与审计；Agent 自己决定记什么 | 自动抽取“长期记忆”、向量库、语义检索、排序、图谱与记忆合并 |
| Tools / MCP | 一个只读 MCP server 的实际调用闭环；固定目录、按 Revision 工具 allowlist、逐调用授权、超时/大小/次数限制、审计与撤销；协议兼容性实测 | 通用连接器市场、任意 URL/stdio 命令注册、全 OAuth 动态接入、第三方写操作自动批准 |
| Model Connection / Secret | 一个可用模型连接、按执行绑定，凭据服务端保存；调用次数/超时和基本用量；可撤销；真实 Agent 自己调用模型 | 多供应商智能路由、复杂预算计费、完整密钥平台 |
| 身份/Policy/Evidence | 用户/项目/Service 授权边界、Revision binding、执行身份、资源/工具/记忆访问关联；管理员与普通用户视图 | 企业 SSO、多组织委派、复杂 ABAC 策略中心 |
| RAG | 先用受控文件和只读检索工具完成场景；若业务验收必须知识检索，再单独纳入 | 通用知识库构建、抓取解析流水线、向量数据库集群 |
| Usage | execution、runtime、tool call、memory 操作和模型请求基础计数 | 商业账单与成本分摊 |

Workspace、授权、身份和证据是跨执行状态及工具使用的基础，不能全部推后。Memory 可选绑定，不要求每个 Agent 使用；MVP 可以先用显式 KV/document，不能把对话历史等同于长期记忆。工具接入首版只做一个完整可控场景，不承诺完整通用 gateway。

## 组件安排

单机验证阶段先保留 Provider + Worker + 三类 Runtime Adapter + VM Broker。新增能力先以明确模块/接口落地，复用 SQLite 作为本机元数据存储、受限目录作为文件存储，不立即引入 Kubernetes、Redis、向量库或多个独立服务。是否拆独立服务由权限隔离、扩容和故障边界决定，不由“能力名字”决定。

- Agent One：Agent/Service/Revision、Session、业务 Execution、用户操作和产品视图。
- Provider：Runtime 计划与租约、Workspace 供给、Memory namespace、Capability Binding、模型/工具连接引用、Usage 与 Evidence。
- Capability Gateway 模块：工具目录、认证、逐次授权、服务端下游凭据、协议适配、限额和调用审计；产品 API 不转发管理员身份给 Agent。
- Agent 接入 Adapter / SDK：为外部 Agent 提供运行上下文和已授权能力，不替换其 Loop；必须用一个真实外部 Agent 验证接入成本，不能只跑平台自写脚本就宣称 BYO。

MCP 认证不能简化为把平台 token 原样传给下游：协议要求 token audience 校验，并禁止 token passthrough；gateway 与下游资源的授权要分开。具体实现时固定协议和 SDK 版本，使用官方 SDK 验证，不自行实现一套似是而非的 JSON RPC。参考 [MCP 官方授权与安全规范](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/draft/basic/authorization/index.mdx) 与 [安全考虑](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/draft/basic/authorization/security-considerations.mdx)；这里是架构依据，不代表已认证或已合规。

## 阶段调整

| 阶段 | 交付切片 | 退出条件 |
| --- | --- | --- |
| P4 | 自动 Runtime 选择、预算、异常矩阵与恢复 | 三后端真实验证、计划可解释、异常容量不丢失、无未解释残留 |
| P4.5A | Agent Version/Revision/执行上下文契约 + Workspace | 一个外部 Agent 以固定摘要接入；两次执行读取保留文件；删除/越权/配额可验证 |
| P4.5B | Capability Binding + 最小 Memory / MCP / Model Connection | 同一 Agent 在授权范围内使用一个只读工具、一个可选 memory namespace 和一个真实模型；越权和撤销实际被拒绝；调用可关联执行 |
| P5A | Agent One 最小控制台与 API | 注册/发布/调用/观察/取消/产物/Workspace/能力绑定页面可操作；明确区分演示任务和 BYO Agent |
| P5B | 真实 BYO 端到端 | 客户 Loop 保持；至少两次执行跨 Runtime 保留同一授权 Workspace/Memory；工具调用与资源状态可追踪 |
| P6 | 集成回归、备份恢复与演示交接 | 完整闭环、异常收敛、恢复演练和限制清单 |
| MVP 后 | 深度记忆、通用 gateway、RAG、企业治理及多节点 | 根据真实 Agent 接入和运行证据选择，逐项定 Gate |

P4.5 会增加原计划之外的实施量，但这是“BYO Agent 平台 MVP”和“Runtime 验证台”的范围差异。先分别完成 A/B 小切片；不在本轮顺便安装未经验证的 memory/gateway 全家桶。

## 必须解决的接入约束

当前用户任务出站隔离：Container 无网络、MicroVM 拒绝出站、VM 无网卡。MCP、模型与 Memory 需要通过受控能力通道接入，不能为了产品演示直接开放整个 LAN/Internet。

P4.5 先验证每种 Runtime 的 Capability Proxy 通道：Container 可用受限本地 socket；MicroVM 需验证只允许访问受控 proxy 的网络策略或现有控制通道；VM 需评估独立 virtio/vsock 通道的双向请求，当前串口 Agent 只有宿主驱动的执行协议，尚不支持任意 Agent 主动调用工具。这是技术验证项，不应现在宣称三后端已支持 MCP。

Secret 引用不等于读取原文权限，授权工具不等于授权全部下游资源，Memory 的可见范围不等于可共享给所有 Agent。Revision 固化引用与策略版本，敏感凭据按运行时解析、轮换与撤销，证据不保存秘密。Workspace 在沙箱销毁后是否保留由显式提交/保留规则决定；运行时切换通过文件/文档状态恢复，不保证进程内存、TCP 连接或 Framework checkpoint 可迁移。

外部 Agent 契约与协议版本在 P4.5 规格阶段固化；模型凭据和目标 Agent 尚待实际接入时确认，当前不以模拟响应通过真实模型 Gate。

## 2026-10-22：真实 Agent 测试对象选择

结合用户询问，优先选择 **LangGraph 官方工具调用 Agent** 作为第一个真实框架接入目标；smolagents 可补代码执行型 Agent，mini-SWE-agent 可补编程任务。参考 [LangGraph quickstart](https://docs.langchain.com/oss/python/langgraph/quickstart)、[smolagents Agent 类型](https://huggingface.co/docs/smolagents/reference/agents)、[mini-SWE-agent quickstart](https://mini-swe-agent.com/latest/quickstart/)。这是针对本项目验证需求的选型建议，不是行业排名。

P4.5A 拆成可验证的小切片：A1 先完成版本/Revision、标准库契约及持久 Workspace 的真实沙箱验证；A2 增加运维预构建、固定摘要的框架依赖环境，接入 LangGraph 官方示例。LangGraph 不属于当前标准库单文件环境，不能靠上传一个 import 文件就宣称已经支持。

A2 可先用确定性模型替身验证真实框架及接入协议，但须明确标记“真实框架、模拟模型”；P4.5B 再接真实模型、工具与授权通道。自建计数示例仅证明契约与文件生命周期，既不算 LangGraph 接入成功，也不算真实客户 Agent 验收。第三方依赖不在任务执行时随意联网 pip install，不更改既有 Cube 模板与 VM 基础镜像的固定身份。

## 2026-10-22：P4.5A2 交付状态

A1 的 Version/Revision、Workspace 已落地；A2 现已完成 LangGraph 1.2.16 真实框架参考资产接入，Provider v0.6.0，镜像 `agentone-provider-lab:4fe7fb50a6d544c9`。同一源码版本在 VM/MicroVM 运行真实 Graph API 工具循环，跨执行读取 Workspace，结果 7 → 11。38 个核心测试及 A1、三后端、调度、历史幂等回归通过，最终无活动租约或任务实例残留。详见 [A2 交付记录](P4.5A2-验证与交付记录.md)。

本轮按用户询问典型 Agent 的方向，以官方 LangGraph 示例派生参考资产验证框架接入。模型明确为 `deterministic_stub`；这不代表真实 LLM/MCP 或客户生产资产验收，后两者仍分别归 P4.5B/P5B。

下一切片 P4.5B 先验证受控能力通道与按执行绑定，再分别完成最小 Memory、只读 MCP 和真实模型调用。保留原有隔离策略、单机并发 1 和 VM 1 CPU / 768 MiB / 4 GiB。模型供应商和凭据在真实模型子阶段确认，凭据留后端。

## 2026-10-22：P4.5B 分片推进

B1 已实现按执行校验的受控 Memory 通道，并通过六组 VM/MicroVM 实测；兼容回归与最终健康均通过。真实 LangGraph 工具节点跨 Runtime 读写同一 namespace，Workspace 不提交；只读、运行中撤销、取消后保留既有写入、删除后拒绝均已验证。模型仍为确定性替身，不代表 MCP/真实模型已交付。

实施与状态以 [B1 交付记录](P4.5B1-验证与交付记录.md) 为准；后续按 [P4.5B 实施计划](P4.5B-能力绑定与外围能力实施计划.md) 分为 B2 只读 MCP、B3 真实模型与秘密绑定、B4 组合及 Session 关联。

## 2026-10-22：P4.5B2/B3/B4 组合验收

按用户提供的 DeepSeek Anthropic 兼容连接，已实现固定只读 MCP、真实模型绑定与持久 Session。真实端到端验收、完整兼容回归与最终健康全部通过。详细状态见 [B2/B3/B4 交付记录](P4.5B2-B3-B4-验证与交付记录.md)。

同一 LangGraph Version 在小 VM/MicroVM 通过真实模型产生工具调用，再由 Agent 调用真正的 MCP stdio 服务，并共用 Session/Memory/Workspace 保留状态。模型名 deepseek-v4-pro[1m] 原样被接口接受，凭据仅服务器 Worker 使用。MCP 是固定公开只读参考服务，不是通用连接器市场或第三方 SaaS；当前不新增 guest 出站权限。

完成该阶段后下一步为 P5A：在 Agent One 最小控制台展示注册/发布/调用、Session、Workspace/Memory、绑定与调用证据。独立产品 Endpoint、客户生产 Agent、通用 gateway、向量记忆与生产级密钥治理仍按后续 Gate 验证。

## 2026-10-22：P5A1.1 实际进展

预置参考Agent的三类后端已打通，Container须operator审核精确owner/版本/source SHA/依赖摘要；VM/MicroVM可继续运行未审核BYO代码，auto不会降级至共享内核。统一模型/MCP/Memory/Workspace/Session的真实闭环和工作台体验完成，仍未开放自主上传/注册/发布或通用镜像。下一切片为P5A2，先明确发布者、调用者、审核者权限与配额，再实现自助接入。


## P5B 用户选定业务Agent验收（2026-10-23）

用户明确表示没有既有真实Agent，并指定新建CSV分析→工具→报告→Workspace保存→历史接续的最小Agent。因此P5B以独立注册的纯Python业务参考Agent验收平台接入契约与能力边界，不将它宣称为外部客户生产代码。Agent Loop/本地统计工具均在guest源码，模型真实调用，不是平台固定CSV任务或deterministic stub。

同一Version在VM→MicroVM→VM共用授权Workspace/Memory/Session，失败/取消后恢复、网页上传/报告下载与状态接续均通过。网页发布Revision仍固定VM。细节见docs/P5B-验证与交付记录.md；后续P6为集成回归、恢复演练和演示交接，外部生产项目仍需独立接入验收。


## 2026-10-23 P6 回归、恢复与交接完成

P5B固定镜像/schema6未变。独立p6-check完成真实三后端一致性、排队/取消/超时/幂等、Worker进程崩溃自动恢复、CSV真实模型闭环；77核心及3模型故障注入通过。私有完整备份 /opt/agent-one-lab/backups/p6-full，恢复副本 /opt/agent-one-lab/recovery/p6-drill，均仅服务器保存。835文件/25业务表一致、离线镜像load、恢复后实际Agent接续通过。整机重启boot_id变化，三个unit active/enabled，CSV Workspace/Memory接续；重启后网络中断经用户确认恢复，不宣称无人值守网络恢复。原5个Workspace未变，0活动租约/真实实例。

交接见 docs/P6-验证与交付记录.md、docs/P6-备份恢复操作手册.md、docs/P6-演示与交接手册.md，源码/镜像清单 deploy/p6/RELEASE.json。P6脚本不是重复初始化工具，不换key重跑已完成模型验收、不重置用户数据。单机MVP收口，后续基于体验反馈另定优先级，外部生产Agent/生产身份/异地容灾仍需独立验收。
