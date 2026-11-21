> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P5B CSV Report Agent

Business reference Agent requested by the user, with its own loop and local tool in `examples/csv-report-agent/agent.py`. No third-party framework; upload immutable source using stdlib-v1. Agent uses only bound model and Memory; CSV statistics execute locally in guest when requested by the model.

Documents: `docs/P5B-CSV报告Agent规格.md`, `docs/P5B-体验指南.md`, `docs/P5B-验证与交付记录.md`.

- Provider: `agentone-provider-lab:c784517937ae158b`, v0.11.0, schema6 unchanged.
- Console: `agentone-console-lab:p5b-1ea2a16fa3246cd1`.
- Existing systemd/compose entrypoints and ports stay in place.
- New `workspace_write` permission is explicitly granted to lab-builder.
- Download scope is the current owner's publication and four fixed filenames, served as plain text attachment.
- No changes to runtime auto policy, Container approvals, secrets mounts or guest network.

Build offline with Dockerfile / Console.Dockerfile. Initial operator configure.py makes a server-only DB backup and captures original workspace hashes before granting workspace_write. Do not rerun setup for routine restarts. Read-only audit.py checks current health, previous data, mounts, quotas, state and orphan lease ledger. Historical baseline checks must be adapted after legitimate user changes, never reset their data.

Tests run with temporary DBs. Provider image: `python -m unittest discover -s tests -p '*core.py' -q` (77), `python -m unittest tests.test_product_api -v`. BFF test mounts tests at /app/tests and deploy/p5b at /checks, runs `python -m unittest discover -s /checks -p test_console.py -v` (5). No new runtime dependencies.

validation/p5b_acceptance.py uses a private progress journal and stable mutation keys. It registers/publishes once, verifies VM→MicroVM→VM on the same source/Workspace/Memory/Session, invalid CSV failure, cancellation and recovery. It is acceptance automation, not onboarding. Do not change keys or remove the journal to repeat model costs. Existing business state may advance after acceptance; current workspace no longer represents an older run, use its immutable execution result/artifact.

Cross-runtime MicroVM revision is an internal operator validation revision; the web publication stays pinned to VM. The UI displays each execution's actual runtime.

Rollback: first require no active executions/leases, restore prior Provider image/env and Console compose from `backups/p5b-*.before`, remove workspace_write from the stored credentials config and restart matching units. Keep schema6 and all current audit/business rows; never overwrite production DB with the pre-stage snapshot merely to roll code back. Backups/credentials stay only on the server; release source and public evidence exclude them.
