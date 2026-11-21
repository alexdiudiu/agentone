> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P5A1.1 可信Container BYO

本阶段在既有Provider锁定镜像上离线叠加源码，v0.9.0/schema5；不重新解析安装依赖。先读取规格，再核对active leases=0，备份数据库与旧compose/.env。`manage_presets.py prepare`创建有journal的私有备份/测试资产与精确版本授权；只执行一次，发生未知响应通过版本hash/资源唯一名查回，禁止删资产绕过配额。

策略目录 `/etc/agent-one-lab/container-trust` root:10001/0750，catalog.json root:10001/0440；API/Worker只读挂载 `/run/container-trust`。只挂专用目录以支持原子替换策略文件，BFF和Guest不挂载。审批精确绑定owner/version/source SHA/dependency profile+hash，缺失/非法/重复匹配一律拒绝。普通API请求不能提交_container_approval。auto仍独立内核；Container须显式any且operator已审核。

Provider空闲升级后运行 `manage_presets.py attach`，仅user-a新增一条ContainerRevision（30→31/32），复用原版本、Session、Workspace和Memory，保留网页访问码。user-b测试夹具新增2条Revision。BFF随后独立更新并重建，以观察原子替换后的console.json单文件挂载。

测试由`validation/p5a11_acceptance.py`负责：API准入边界、真实Container标准库/安全属性、失败/取消/超时/实时撤销/恢复、CSV兼容、预置LangGraph Container→VM→MicroVM真实模型/MCP状态接续。完成后撤销测试版本授权、删除测试Workspace/Memory内容，保留审计和已审核生产版本。测试可能产生少量真实模型费用，生产成功运行会继续原Workspace计数，禁止自动重试未知模型响应。

回退：先停新提交并等待/取消活动任务且租约全部释放，停console，移除Container入口后回到旧console镜像。Provider旧镜像不支持ContainerRevision，禁止在旧代码上开放此Revision；可以先撤销Container政策并在新版将相关任务收敛后回退。schema没有升级；不要用旧DB覆盖新状态。compose/.env备份在服务器backups，原版本/策略/新数据需保留。

发布记录：Provider revision be88458f580b7ab7，image sha256:29e704037480e1b332a5d7ef22af4dcb8d9254ac3293c9cf4f8b7bac4a616487；console image sha256:3ad7192e03bd06df76ade6de868d9549b17457ab42b0fe00bfe06788f8838764。

最终测试夹具已删除Workspace/Memory内容且授权撤销，不要盲目重跑prepare/attach/完整acceptance；另开验收批次应先规划新资源和journal。升级后先等/health与Worker heartbeat就绪，再运行check_deployment.py确认API和Worker都看到只读策略目录。

BYO /workspace显式exec/128MiB，支持Pydantic等原生扩展mmap；这是允许执行已审核代码的容器内临时目录，不是宿主挂载。/tmp保持noexec，CSV仍用原16MiB工作区。真实Docker原生扩展回归检查覆盖此边界。
