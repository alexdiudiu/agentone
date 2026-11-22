# Console productization evidence (2026-11-21/22)

Final image: `agentone/phase1:batch-a-v32`.

## Real-browser acceptance

`tests/console_productization_accept.js` against `http://172.16.3.14:30088/`:

- `acceptance.json` — entries `/`, `/next/`, `/classic`; login; agent → version → publication → service revision r1; session turn SUCCEEDED; v2 publication → service revision SWITCH r2; application create/bind/credential one-time modal; mobile 390px no horizontal overflow.
- `overview-desktop.png`
- `service-desktop.png`
- `service-r2-desktop.png`
- `session-desktop.png`
- `application-desktop.png`
- `application-mobile.png`

## Revision persistence

- `agent_service_revisions` additive table; CREATE on deploy, SWITCH on switch, MIGRATED_BASELINE for existing services.
- `GET /api/deployments/{id}/revisions`; owner-scoped.
- PostgreSQL tests 11/11 including revision create/switch/owner scope and foreign publication rejection.
- `wp1-regression-v32.json`, `wp2-regression-v32.json`.

## Entry points

- `/` new console
- `/next/` alias
- `/classic` previous Batch B console
- `/legacy` old task page

## Boundaries

- No IAM/SSO/MFA, billing, multi-region, service catalog, public/private custom domain, SLA/status/ticket, or metrics time-series yet.
- No separate service instance inventory; page states instances are created per execution and zero does not mean failure.
- No owner-side Memory content browser; Memory remains version-bound and runtime-scoped.
- No app-scoped audit/usage tables yet; page shows real credentials, bindings, sessions and end users only.
