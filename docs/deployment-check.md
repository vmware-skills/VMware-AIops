# Local deployment report (candidate)

[中文](deployment-check-CN.md)

The reviewed paired Policy candidate provides the version-1 local manifest/report
contract. Install the acceptance kit artifacts into an isolated environment;
existing consumer locks and published versions are unchanged.

```sh
vmware-aiops-deployment-check --manifest instance.json --format json
vmware-aiops-deployment-check --manifest instance.json --format text
```

The independent entry imports no VMware-AIops config/doctor, creates no listener,
and makes no backend request. The manifest must use `skill: "aiops"`. Blank
flags fall back to declared environment, then library defaults; this preflight
process's environment is not the service environment. Missing paired Policy API
exits 2 with installation guidance. `--help` works with the old Policy API.

For an explicitly selected **normal service startup**:

```sh
vmware-aiops mcp --expose read --deployment-evidence /owned/new-startup.json
```

Normal startup/configuration behavior remains active. The evidence is captured
after configuration/exposure/auth, before binding; it does not invoke a backend
tool. Default startup has no export. Existing paths are refused; export failure
stops that launch with exit 2. The no-argument `vmware-aiops-mcp` console remains
unchanged. Use the CLI `mcp` subcommand to select this option.

A file export is an unverified historical observation when read back. Even a
matching PID/UUID/time cannot prove a currently effective service. CLI JSON/text
retain `current_effective: unknown`; exit 2 for unknown/error is expected. Declared
insecure configuration yields exit 1. No platform RBAC, trusted approval or
durable audit guarantee is added. Windows ACLs remain unknown. Audit references
are metadata-only, without SQLite opens/writes; existing/current rows and persistent
writeability remain unknown. Token names/digests, raw config/paths/errors and full
environment are absent from report output.

The Policy candidate's `docs/deployment-check.md` and packaged
`deployment_manifest_v1.schema.json` / `deployment_report_v1.schema.json` are the
canonical full contract. Local synthetic regressions, installed CLI/actual SDK
stdio startup and Windows native results are reported separately in the PR/kit.
