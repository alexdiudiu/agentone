# P5B：CSV 报告 Agent 端到端验证

2026-10-22立项，2026-10-23交付。状态：实现、部署、网页和真实运行验收完成。用户没有既有业务Agent，明确选择本阶段新建的纯Python CSV报告Agent作为P5B验收资产；这验证业务型参考Agent的BYO闭环，不代表客户生产代码已验收。

## 产品规格

体验成员在“我的 Agent”选择已发布的CSV报告服务，上传UTF-8 CSV到其Workspace的data.csv，输入分析问题并运行。真实模型自行产生summarize_csv工具调用；Agent在guest内调用本地统计函数，将统计结果回传模型生成中文解读，保存report.md、stats.json、history.json及原data.csv。下一次运行读取历史、比较记录并延续run计数。

默认服务使用小VM1CPU/768MiB/4GiB，绑定模型与Memory读/写，不需要额外框架或MCP连接。统计工具由Agent源码拥有，不冒充远程MCP。模型只接收有界聚合统计与历史摘要，不发送原始CSV。CSV最多12000 UTF-8字节、200数据行、8列、4个数值列；表头唯一非空，每列名最多32字符，单元格最多128字符。数值列支持有限十进制，空值单列计数，非数值列不求和；无数值列/不规则CSV/非有限数字等明确失败。

生成报告包括确定性统计表、真实模型解读、数据SHA及上一次成功记录。模型不调用工具、模型不可用或返回格式不符时执行失败，不以模板或假模型补成成功。最多3次模型调用、保留最近8条成功历史。Workspace记录是连续性的权威，Memory是独立的最后摘要，明确其写入立即生效且不随取消回滚。

新增Workspace CSV上传是独立授权workspace_write；原体验码仍为共享lab-builder作者身份。上传不执行Agent、调用不发布新版本，发布不自动运行。上传只修改当前owner发布的data.csv并保留其他文件；使用预期Workspace revision和幂等键，忙碌、版本冲突与跨owner访问拒绝。默认不更改Runtime选择、Container审核或原参考Agent数据。

网页可读取/下载report.md、stats.json、history.json、data.csv，均需当前发布所有权；下载纯文本附件，不执行模型生成内容。输入与报告作为用户数据处理，仅可信LAN测试，保持现有秘密挂载边界。

## 技术规格

新建 examples/csv-report-agent/agent.py 与示例CSV，无第三方依赖，遵循agentone-python-v1。平台能力SDK只用于model.call和Memory；统计函数、循环、历史与报告逻辑全部在上传源码中。

模型代理原有runtime_info工具契约继续兼容，新增一个固定summarize_csv空参数schema；不接受任意函数schema、URL、文件名或宿主工具命令，不新增网络权限。沿用4KiB模型请求、512输出tokens、单执行最多4次模型/16次总能力预算；Agent使用更紧的3轮限额。

Provider新增POST /publications/{ref}/csv，payload={expected_workspace_revision,csv_text}，Idempotency-Key必填；复用product_receipts与单事务Workspace更新。按owner+发布+操作+键记载请求SHA和返回revision；同请求重试在busy/revision检查前返回原结果，同键异内容409。CSV最多12KB；BFF该写端点上限20KB，其他端点保持旧限制。workspace_write grant由运维显式加入lab-builder，schema6不变。

新增只读下载端点GET /publications/{ref}/files/{name}，只接受上述四个固定文件名，读取当前授权Workspace，返回text/plain attachment、nosniff/no-store，禁止任意路径。下载的是当前成功快照中的文件，旧运行与当前文件的区分在UI说明。

P5B技术验收复用内部Revision API，将同一个不可变Agent Version在VM→MicroVM→VM执行，共用原Workspace/Memory/Session；MicroVM是运维创建的验收Revision，网页发布的Revision仍固定VM，不新增按对话切Runtime功能。历史展示执行实际Runtime以免把验收记录误认为VM。

使用现有lab-builder剩余配额：新增1个产品/1个发布，少量底层验收Revision，不删除旧资源、不重置用户数据。升级前服务器私有SQLite备份；镜像离线层叠，Provider与Console独立固定版本；无需新组件或数据库迁移。

## 验收 Gate

- [x] 独立Agent真实模型驱动统计工具、精确Decimal统计、模型失败不伪成功、Workspace协议与历史有界。
- [x] 上传授权/owner/路径/大小/busy/revision/并发幂等与失败回滚；下载身份及内容边界；旧模型工具和入口兼容。
- [x] 实际VM→MicroVM→VM，至少两份CSV与三次成功执行，数据统计正确、历史/Memory接续、记录实际Runtime；模型调用/工具trace/文件SHA可核对。
- [x] 非法CSV执行失败不提交Workspace，修正后恢复；运行取消不提交Workspace，随后再运行成功；无资源残留。
- [x] 网页上传→运行→查看/下载报告→第二次接续；桌面及手机宽度可用，无凭据送入浏览器/guest。
- [x] 最终健康、原参考数据保留、交付记录、固定镜像与源码证据归档。
