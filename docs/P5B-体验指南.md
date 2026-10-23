# P5B CSV报告助手体验指南

入口：[Agent One](http://192.168.12.215:18180/console)。使用原体验码，进入“我的 Agent”，在“已发布的私有服务”选择 **CSV 报告助手 · vm**。这是已注册的纯Python Agent，不需要自己安装框架或填写模型凭据。

## 完整体验

1. 展开“上传 CSV 到当前服务 Workspace”，下载示例CSV，选择文件并点击“保存到 Workspace”。保存为固定data.csv，原报告/历史保留，此时没有自动运行。
2. 在任务输入中填以下JSON，点击“调用 Agent”。也可直接使用默认 `{}`。

```json
{"question":"请分析CSV的金额和数量，生成简短中文报告，并说明与上次成功记录的变化。"}
```

3. 等待小VM准备完成。模型自行请求summarize_csv，Agent在guest里计算统计，再请真实模型解读，成功后提交报告和历史。
4. 查看“本次运行报告”和结果中的statistics、comparison、trace；右侧可下载当前Workspace中的report.md、stats.json、history.json、data.csv。
5. 上传“新增一行的 CSV”，再次运行。报告会展示上次成功记录、数据是否变化、行数变化；history.json持续累加成功次数，保留最近8条详细记录。

示例CSV：第一份3行，amount合计400、quantity合计6；第二份4行，amount合计450、quantity合计7。统计用Decimal计算；均值最多6位小数。模型负责选择工具和生成解读，数值以报告的精确统计表为准。

## 状态与限制

同一发布共享Workspace/Memory/Session，刷新和重新登录不清空文件。上传数据会增加Workspace revision，分析成功再次增加；“成功记录次数”只计算分析成功，不能等同于Workspace revision。

非法CSV或模型失败不会提交Workspace；取消也不提交该次Workspace。已成功Memory写入是立即持久化，极端取消时可能领先于Workspace，Agent始终以Workspace历史为权威。修正CSV后可以继续运行，不需要重新发布。

当前下载链接指向最新成功Workspace快照；查看旧运行时，“本次运行报告”来自那个执行的不可变结果，两个时间范围不同。报告以纯文本呈现/下载，不执行模型生成内容。

CSV要求：UTF-8、1–12000字节、1–200数据行、最多8列，唯一非空表头且每个最多32字符、单元格最多128字符、最多4个数值列。非有限数值、绝对值超过1e12或小数指数超出[-12,12]拒绝；文本列不求和，空值单独计数。上传按钮只做文本/大小检查，完整CSV和统计检查在Agent运行时完成。

网页发布固定VM1核/768MiB/4GiB，全局并发1。验收记录中也有同代码的MicroVM运行，它来自运维的跨后端验收Revision；页面会显示执行实际Runtime，不能通过问题文字切换发布环境。Container审核策略未改变。

同一体验码的成员共用lab-builder作者空间。模型只接收问题、有限历史和聚合统计，原始CSV不发送给模型；有用户选择的列名等元数据会出现在统计中。此阶段为业务型参考Agent验证，不代表客户生产Agent或生产多租户平台已验收。
