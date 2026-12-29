<!-- mcp-name: io.github.vmware-skills/vmware-aiops -->

MCP onboarding: [positioning, connections, safety and audit](https://github.com/vmware-skills/marketplace/blob/main/docs/mcp-guide.md).

> **New in 2.6.0 — vLCM (appliance acceptance pending):** seven MCP tools and `vmware-aiops lcm` commands cover image discovery, readiness/status, drafts, staging, image-mode conversion and remediation. Read-only lab checks and synthetic regressions passed; real upgrades, reboot and conversion remain unverified. Inspect previews, blockers and unknown fields; do not treat task submission as an upgrade success. See RELEASE_NOTES.md for acceptance limits.


# VMware-AIops

<!-- weekly-highlights:2026-12-07:start -->
## This week — 7–13 December 2026

Based on main and published releases at the time of this update.

- Released 2.5.4 and 2.5.5: abort OVA imports with unmapped disks, retain authored refusal/recovery guidance, and report an unconfirmed lease state when abort fails.
- Added explicit datacenter/cluster selection to VM creation and OVA deployment; ambiguous cluster names are refused. NFC upload URLs and temporary tickets are withheld from errors.
- Added repeated-stop-signal regression coverage. These changes were validated locally; no new live OVA deployment is claimed.

See [release notes](RELEASE_NOTES.md) for details.
<!-- weekly-highlights:2026-12-07:end -->

<a id="readme-overview"></a>

Turn VM lifecycle requests into explicit, auditable operations for vCenter and ESXi.

English · [简体中文](https://github.com/vmware-skills/VMware-AIops/blob/main/README-CN.md)

Community-maintained · MIT · Not an official VMware/Broadcom product.

[![24-second illustrative investigation demo](https://raw.githubusercontent.com/vmware-skills/marketplace/main/assets/demos/vmware-skills-en.gif)](https://github.com/vmware-skills/marketplace/releases/download/demos-2026-11-13-operations/vmware-skills-en.mp4)

Synthetic-data GIF; video includes redacted historical screenshots. [Download the AI-narrated family introduction (~3 min)](https://github.com/vmware-skills/marketplace/releases/download/demos-2026-11-13-operations/vmware-skills-en.mp4)

<a id="readme-capabilities-and-workflows"></a>

## Why use it?

- Deploy and manage VMs, snapshots and guest tasks.
- Preview destructive actions and inspect task results.
- Use dedicated companion modules for focused investigations.

<a id="readme-quick-start"></a>

## Get started

Install the published CLI and inspect its commands:

```sh
uv tool install vmware-aiops==2.6.0
vmware-aiops --help
```

Requires uv and Python >=3.10. Configure targets and credentials locally before remote queries. [Setup guide](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/setup-guide.md).

One-click installs, after `init`: [Claude Desktop extension (.mcpb)](https://github.com/vmware-skills/VMware-AIops/releases/download/v2.6.0/vmware-aiops-2.6.0.mcpb), which offers read-only tools until you change its setting · [Install in VS Code](https://insiders.vscode.dev/redirect/mcp/install?name=vmware-aiops&config=%7B%22type%22%3A%22stdio%22%2C%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--from%22%2C%22vmware-aiops%3D%3D2.6.0%22%2C%22vmware-aiops-mcp%22%5D%7D). Both run the pinned 2.6.0 server and read the configuration `init` wrote.

For agent-host installation, use the [setup guide](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/setup-guide.md) and [Cursor, Codex, Gemini CLI, Cline and local-model examples](https://github.com/vmware-skills/marketplace/blob/main/docs/agent-hosts.md).

Choose a model with the [shared model-fit workflow](https://github.com/vmware-skills/marketplace/blob/main/model-fit/RUNNER.md): compare the same tasks, review quality and safety, then select the smallest tested passing configuration per task group; this is not a production guarantee.

<a id="readme-safety-and-audit"></a>

## Know the boundaries

Includes sensitive infrastructure writes, guest execution and file transfers. Account permissions, local Policy and host-path boundaries apply; confirmation is not independent human approval.

<a id="readme-mcp-configuration"></a> <a id="readme-troubleshooting"></a> <a id="readme-reference"></a>

## Go deeper

- [Capabilities](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/capabilities.md)
- [CLI reference](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/cli-reference.md)
- [Agent guardrails](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/agent-guardrails.md)
- [Detailed usage and architecture](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/detailed-guide.md)
- [MCP launch configuration](https://github.com/vmware-skills/VMware-AIops/blob/main/.mcp.json)
- [Canonical skill instructions](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/SKILL.md)

<a id="readme-companion-skills"></a>

Part of [VMware Skills](https://github.com/vmware-skills/marketplace): 15 skills, 14 MCP servers and one shared Policy library. If it helps your work, star the family portal.

<a id="readme-license"></a>

[Share setup progress or a first result](https://github.com/vmware-skills/marketplace/issues/new?template=setup-feedback.yml) · [Using it at your organization?](https://github.com/orgs/vmware-skills/discussions/71) · [Report a bug](https://github.com/vmware-skills/VMware-AIops/issues) · [MIT](https://github.com/vmware-skills/VMware-AIops/blob/main/LICENSE)

## MCP result contract

Offset-capable listings expose `next_offset`; stop when it is null rather than looping on `truncated`. Failed calls provide `structuredContent.vmware_error` through Policy 1.26.0. Existing text, legacy flags, success values and confirmation checks remain unchanged. See the [contract](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/mcp-result-contract.md).

Testing: [local tests and validation boundaries](TESTING.md).

[Local deployment report (candidate)](docs/deployment-check.md) — explicit local manifest and optional startup evidence.
