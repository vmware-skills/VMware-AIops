<!-- mcp-name: io.github.vmware-skills/vmware-aiops -->

MCP 接入：[定位、连接方式、安全与审计指南](https://github.com/vmware-skills/marketplace/blob/main/docs/mcp-guide-CN.md)。

> **2.6.0 新增 vLCM（待真机验收）：** 七个 MCP 工具与 `vmware-aiops lcm` 命令，覆盖镜像、就绪/状态、草稿、预下载、模式转换及升级。已验证实验室只读查询与模拟回归；尚未真机验收升级、重启和转换。请先核预览、阻塞与未知项，任务提交不代表升级成功。验收边界见 RELEASE_NOTES.md。


# VMware-AIops

<!-- weekly-highlights:2026-12-07:start -->
## 本周更新 — 2026 年 12 月 7–13 日

以下区分截至本次更新时的主线改动与已发布内容。

- 发布 2.5.4 与 2.5.5：遇到无法映射的 OVA 磁盘时中止导入，保留拒绝与恢复建议；lease 中止失败时明确状态未确认。
- VM 创建与 OVA 部署支持显式选择数据中心和集群，拒绝含糊的重名集群；错误信息不再回显 NFC 上传 URL 和临时票据。
- 补充连续停止信号的回归测试。本批通过本地验证，不宣称新增真机 OVA 部署验收。

详见[发布说明](RELEASE_NOTES.md)。
<!-- weekly-highlights:2026-12-07:end -->

<a id="readme-overview"></a>

把 vCenter 和 ESXi 的虚拟机运维需求变成明确、可审计的操作。

[English](https://github.com/vmware-skills/VMware-AIops/blob/main/README.md) · 简体中文

社区维护 · MIT 开源 · 非 VMware/Broadcom 官方产品。

[![24 秒调查示意演示](https://raw.githubusercontent.com/vmware-skills/marketplace/main/assets/demos/vmware-skills-zh.gif)](https://github.com/vmware-skills/marketplace/releases/download/demos-2026-11-13-operations/vmware-skills-zh.mp4)

GIF 使用合成数据；视频包含脱敏的历史截图。[下载家族 AI 配音介绍（约 3 分钟）](https://github.com/vmware-skills/marketplace/releases/download/demos-2026-11-13-operations/vmware-skills-zh.mp4)

<a id="readme-capabilities-and-workflows"></a>

## 能解决什么问题？

- 部署与管理 VM、快照和 Guest 任务。
- 预览破坏性操作，检查任务结果。
- 通过专业配套模块完成调查。

<a id="readme-quick-start"></a>

## 快速开始

安装已发布 CLI，并查看可用命令：

```sh
uv tool install vmware-aiops==2.6.0
vmware-aiops --help
```

需要 uv 与 Python >=3.10。远程查询前，在本地配置目标与凭据。[配置指南](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/setup-guide.md)。

执行 `init` 后可一键安装：[Claude Desktop 扩展（.mcpb）](https://github.com/vmware-skills/VMware-AIops/releases/download/v2.6.0/vmware-aiops-2.6.0.mcpb)，默认只提供只读工具，可在设置中改为全部 · [在 VS Code 中安装](https://insiders.vscode.dev/redirect/mcp/install?name=vmware-aiops&config=%7B%22type%22%3A%22stdio%22%2C%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--from%22%2C%22vmware-aiops%3D%3D2.6.0%22%2C%22vmware-aiops-mcp%22%5D%7D)。两者运行固定的 2.6.0 版本，读取 `init` 写入的配置。

Agent 宿主安装见本模块的[配置指南](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/setup-guide.md)，以及 [Cursor、Codex、Gemini CLI、Cline 与本地模型示例](https://github.com/vmware-skills/marketplace/blob/main/docs/agent-hosts-CN.md)。WorkBuddy 用户可在 [SkillHub](https://skillhub.cn) 搜索 `vmware-aiops` 安装技能，并按 [WorkBuddy 说明](https://github.com/vmware-skills/marketplace/blob/main/docs/agent-hosts-CN.md#workbuddy) 注册 MCP。

选模型可用[共享模型自测流程](https://github.com/vmware-skills/marketplace/blob/main/model-fit/RUNNER-CN.md)：统一任务、复核质量与安全，再按任务组选择最小已测通过配置；不代表生产质量保证。

<a id="readme-safety-and-audit"></a>

## 使用边界

包含敏感基础设施写操作、Guest 执行及文件传输。受账号权限、本地 Policy 和主机路径边界约束；确认参数不是独立人工审批。

<a id="readme-mcp-configuration"></a> <a id="readme-troubleshooting"></a> <a id="readme-reference"></a>

## 详细文档

- [能力范围](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/capabilities.md)
- [CLI 用法](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/cli-reference.md)
- [Agent 使用约束](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/agent-guardrails.md)
- [详细用法与架构](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/detailed-guide-CN.md)
- [MCP 启动配置](https://github.com/vmware-skills/VMware-AIops/blob/main/.mcp.json)
- [唯一技能指令正本](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/SKILL.md)

<a id="readme-companion-skills"></a>

属于 [VMware Skills 家族](https://github.com/vmware-skills/marketplace/blob/main/README-CN.md)：15 个 skill、14 个 MCP server 与一个共享 Policy 库。如果对你有用，欢迎 Star 家族门户。

<a id="readme-license"></a>

[分享接入进度或首次结果](https://github.com/vmware-skills/marketplace/issues/new?template=setup-feedback.yml) · [在团队中使用？](https://github.com/orgs/vmware-skills/discussions/71) · [报告问题](https://github.com/vmware-skills/VMware-AIops/issues) · [MIT](https://github.com/vmware-skills/VMware-AIops/blob/main/LICENSE)

## MCP 结果契约

支持 offset 的列表提供 `next_offset`，值为 null 时停止翻页，不要用 `truncated` 循环。失败调用由 Policy 1.26.0 提供 `structuredContent.vmware_error`。保留原有文本、旧标记、成功值与确认机制。详见[契约说明](https://github.com/vmware-skills/VMware-AIops/blob/main/skills/vmware-aiops/references/mcp-result-contract-CN.md)。

测试：[本地测试与验收边界](TESTING-CN.md)。

[本地部署报告（候选）](docs/deployment-check-CN.md)：显式本地 manifest 与可选启动证据。
