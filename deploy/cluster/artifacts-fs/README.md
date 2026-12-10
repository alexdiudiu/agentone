# AgentOne artifacts CephFS

节点开发与备份制品统一写入 `/data/agentone-artifacts`，按项目、用途、日期或节点分目录。构建镜像、打包、分发和备份前先检查实际挂载，临时制品也写在该共享盘上：

```sh
test "$(findmnt -n -M /data/agentone-artifacts -o FSTYPE)" = ceph || exit 1
```

检查失败时停止写入，防止同名本地目录占满系统根分区。含凭据的备份遵循 [仓库规则](../../../AGENTS.md) 的节点私有存储约束。

- 文件系统 `agentone-artifacts`（meta/data 池：`cephfs.agentone-artifacts.*`），挂载点 `/data/agentone-artifacts`，5 台 K8s 节点共享。
- 客户端 `client.artifacts`（aes 经典密钥，兼容旧 mount.ceph）：`mon allow r`、`mds allow rw`、`osd allow rw` 到两个池。
- 挂载参数：`name=artifacts,secretfile=/etc/ceph/artifacts.secret,mds_namespace=agentone-artifacts,noatime,_netdev`，已写入 `/etc/fstab`。
- 目录：`materials/{build-artifacts,models,cuda,ollama}`、`nodes/<host>`。
- 迁移：`migrate-materials.sh` 默认 `MODE=move`，rsync --checksum 后逐项校验再删除源；定时器每小时运行，日志 `/var/log/agentone-artifacts-migrate.log`。默认只移动旧镜像 tar 与旧的 `agentone-v4*.????` 构建目录；models/CUDA/ollama 需在 `/etc/agentone-artifacts.list` 中显式启用。

## 部署与验证（2026-11-30）

- 新建 CephFS `agentone-artifacts`，池 `cephfs.agentone-artifacts.meta` / `.data`；MDS active；可用容量约 21T。
- 客户端 `client.artifacts` 使用 `ceph-authtool --key-type aes` 的经典密钥（集群新默认密钥类型旧版 `mount.ceph` 无法解析）；`mon allow r`、`mds allow rw`、`osd allow rw` 两个池。
- 节点缺少 `mount.ceph`/`libceph-common.so.2`/`libfmt.so.8`：从 ebn0001 复制 helper 与依赖到其余 4 台（`/usr/lib64/ceph`、`/usr/lib64`），并 `modprobe ceph`；ecm0001 原本未加载模块。
- 5 台节点均已挂载并写入 `/etc/fstab`；`nodes/<host>.txt` 从任一节点可见，读写在 5 台间共享。
- 定时器 `agentone-artifacts-migrate.timer` 在 5 台 enabled/active；脚本 `migrate-materials.sh` 以 rsync `--checksum` 传输后逐项 `cmp`/`diff` 校验，再删除源。
- 首次迁移结果：58G 旧镜像 tar 与 `agentone-v4*.????` 构建目录移入 `materials/build-artifacts/<host>/`；根盘使用率 ebn0001 95%→72%、ebn0003 65%→39%、ebn0002/hci0001 32%、ecm0001 9%。models/CUDA/ollama 未移动，需在 `/etc/agentone-artifacts.list` 显式启用。
- Ceph 健康仍为 `HEALTH_WARN`：`mon.ebn0001` 掉线（2/3 quorum），挂载显式使用 `10.34.3.14,10.34.3.12`；建议后续修复第三个 mon。

## mon.ebn0001 修复与物料迁移（2026-11-30）

### mon 掉线修复

- 现象：mon.ebn0001 自 11/29 21:09 起退出，systemd 报 "Start request repeated too quickly"；重启后一直 probing，日志 `handle_auth_bad_method ... Permission denied`。
- 根因：ebn0001 本地 `quay.io/ceph/ceph:v20.2.5` 标签被后来的拉取覆盖为另一构建（digest `9f5c1257…`），与集群其它 daemon 使用的 `4337ac8a…` 不一致；mon 密钥本身一致。
- 处理：停止 mon 单元 → 将 `unit.run`/`unit.image` 中的镜像改为集群 digest `quay.io/ceph/ceph@sha256:4337ac8a...` → 启动（quorum 恢复 3/3）→ `ceph orch daemon redeploy mon.ebn0001` 让 cephadm 状态对齐。
- 结果：`mon: 3 daemons, quorum ebn0001,ebn0003,ebn0002`；CEPHADM_FAILED_DAEMON 与 MON_DISK_LOW 消失。剩余 HEALTH_WARN 仅为 aes 客户端密钥类型（client.artifacts 与既有 CSI 密钥），属预期告警。

### 物料迁移

- `/etc/agentone-artifacts.list` 启用 models、ollama-pilot、ollama 安装包、CUDA 安装包；脚本支持 `{host}` 展开，按节点分目录。
- 已迁移：ebn0001 models 11G、ollama 2.7G、CUDA 4.2G；ecm0001 CUDA 4.2G。共享文件系统当前约 79G（build-artifacts 58G、models 11G、CUDA 8.3G、ollama 2.7G）。
- 根盘：ebn0001 45%（36G 可用），ecm0001 5%；其余节点维持 32–39%。
- 5 台节点仍全部挂载，`nodes/<host>.txt` 互相可见；小时级 timer 继续生效。
