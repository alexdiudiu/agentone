> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P5A2 lab deployment

See `docs/P5A2-自助注册绑定发布规格.md`, `docs/P5A2-体验指南.md` and `docs/P5A2-验证与交付记录.md`.

Images build offline on the lab server using the verified local immutable baseline. `Dockerfile` layers Provider source; `Console.Dockerfile` layers the browser/BFF source. Do not run configure.py for routine restarts: it is initial operator setup, including a private DB backup and explicit author grants.

- Provider: `agentone-provider-lab:27ba2b853beeab79`.
- Console: `agentone-console-lab:p5a2-8446d35ddc751496`.
- Compose: existing `deploy/p1/compose.yaml` (private server `.env`) and `deploy/p5a1/compose.yaml`.
- systemd units: `agentone-provider-lab.service`, `agentone-console-lab.service`, `agentone-vm-broker.service`, all enabled.
- LAN Console18180; Provider18100 loopback; no new ports.
- Schema6 adds tables, preserves schema5 resource records.

Read-only post-reboot check: `python3 deploy/p5a2/audit.py`. It compares the original preset Workspace with the pre-stage backup; legitimate later user runs will require adapting that historical comparison, never resetting their data to make an assertion pass.

Core checks: image `python -m unittest discover -s tests -p '*core.py' -q`, dependency directory read-only mounted. HTTP check `python -m unittest tests.test_product_api -v`; uses stdlib HTTP+uvicorn, no new runtime dependency. BFF checks mount `/app/tests` and this folder, then `python -m unittest discover -s /checks -p test_console.py -v`. Core tests use temporary databases, never production DB.

`validation/p5a2_acceptance.py` writes only lab-builder, with fixed registration/publication/invocation keys. Its exact original request bodies allow safe replay; it is evidence automation, not a user onboarding script. Do not change keys to rerun real model work, and do not rerun older stage seed/acceptance scripts against full owner quotas.

Rollback requires idle execution/lease state; preserve all DB tables and audit rows. Restore previous image tags/env and Console compose, then restart the matching units. Disable author access through both config mapping and grants; deleting a credentials-file entry does not revoke an already seeded DB token. Rotate a revoked user's token instead of deleting foreign-key referenced history. Full private backup remains only on the server.
