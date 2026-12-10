# AgentOne 仓库开发规则

## 当前主线与事实来源

- 先读根 README、`docs/cluster/README.md` 与 `docs/cluster/仓库基线与目录边界.md`。
- 以用户已确认决定、`docs/cluster/AgentOne-产品目标与功能基线.md`、当前批次冻结范围为产品依据；2026-08 收敛计划仅供历史参考。不要从旧代码存在推导“当前已交付”。
- 当前运行路径是 `agentone/` + `provider/task_ledger.py` + 四节点 Kubernetes/Cube/KubeVirt/独立 Ceph。`console/`、旧 Provider、旧部署脚本是复用参考，不是默认运行入口。
- 已实现、已部署、已验收、未完成分别报告。历史报告不证明当前现场状态；本地语法/单测不证明真实运行。

## 修改与兼容

- 保留现有工作；不要清理不属于本次工作的文件，也不要整目录搬迁 `provider/`。当前账本仍从中导入。
- Batch B 复用旧版产品语义，但须替换本地 SQLite、进程锁、Docker socket 和单机路径等依赖。
- 平台 owner、客户应用、业务最终用户与运行时工作负载身份应区分；单租户不意味着共享私有资源。
- 账本 lease/fencing、未知副作用观测、终态与资源释放责任不能为通过测试而绕过。
- 需要改动旧代码时按依赖处理；不要求重建旧单机现场才可推进不相关工作。

## 部署与数据边界

- 资源归属：默认只操作 `agentone-*` 命名空间；`gpustack-system`、`gpustack-default`、`k8s-vms` 属于其他项目，不读取、不修改、不删除；`kube-system`、`ceph-csi`、`cube-system`、`kubevirt`、`cdi` 是共享依赖，只在明确授权的事故修复中操作。详见 `docs/cluster/资源归属与变更边界-20261202.md`。
- 节点级网络/存储/运行时（Calico、iptables、containerd、Ceph OSD、系统盘）变更须逐项授权、先备份并记录回退；不把一次性事故修复当作后续常规权限。
- 平台：`deploy/phase1/README.md`；网络：`deploy/phase3/`；Cube：`deploy/cluster/deploy-cube.sh`；CSI：`deploy/cluster/cephadm/apply-csi.sh`。
- 不递归 apply `deploy/`，不使用历史 Rook 清单，不运行一次性磁盘准备脚本作为例行升级。
- 不初始化/擦除 Ceph OSD、系统盘、本地数据盘；保持既定 Ceph 两副本和 min_size。
- 明确镜像版本构建，不复用已发布 tag；数据库迁移前备份并说明回退，既有 Secret 不得隐式覆盖。
- 生产凭据仅放节点私有文件/K8s Secret，不进仓库、报告、截图或日志。示例只能使用明显占位值。
- 节点上的开发和备份制品统一存放在 CephFS `/data/agentone-artifacts`，按项目、用途、日期或节点分目录。构建包、镜像 tar、分发副本和备份制品的临时输出也使用共享盘，禁止写到系统根分区的 `/root`、`/tmp` 等路径。
- 写入前用 `findmnt -n -M /data/agentone-artifacts -o FSTYPE` 确认该路径是独立挂载点且类型为 `ceph`。检查失败即停止制品写入，不创建同名目录作为回退。含凭据的备份按节点私有存储规则处理，共享盘只接收脱敏制品。

## 验证与交付

- 使用 `tests/README.md` 的分组入口；集群本地测试、独立 PostgreSQL 测试、现场端到端、旧版兼容分别记录。
- PostgreSQL 破坏性测试只用独立 `*_test` 库；DSN 未配置时的跳过不算通过。
- 当前集群依赖按 `deploy/phase1/Containerfile`；旧 `provider/requirements.txt` 不代表集群依赖。
- 文档改动验证链接；构建/部署入口改动验证参数和失败行为，不能为了核查而部署或碰业务数据。
- 新增当前源码、测试、部署资产和非敏感交付文档应纳入 Git；大型输出和原始现场证据是否入库按基线边界决定，不能 `git add .`。
- 用户已授权的可逆实现与验证持续推进。范围变化、不可逆数据操作或扩大权限须明确影响后再处理。
