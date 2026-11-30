# AgentOne artifacts CephFS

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
