# 本地部署报告（候选）

[English 正本](deployment-check.md)

已审配对 Policy 候选提供 version-1 本地 manifest/report 契约。验收包在隔离环境安装，
当前消费者依赖锁和已发布版本保持。

```sh
vmware-aiops-deployment-check --manifest instance.json --format json
vmware-aiops-deployment-check --manifest instance.json --format text
```

独立入口不导入 VMware-AIops config/doctor、不监听、不访问后端。manifest 必须指定
`skill: "aiops"`。空 flag 回退到声明 environment，再回退库默认值；预检进程环境不代替
服务环境。配对 Policy API 缺失时友好退出2；旧 API 下 `--help` 仍可用。

显式选择正常服务启动导出：

```sh
vmware-aiops mcp --expose read --deployment-evidence /owned/new-startup.json
```

服务保留既有配置/启动行为，配置/暴露/auth 后、绑定前捕获，不调用后端工具；默认不导出。
已有路径拒绝，导出失败停止该次启动并退出2。无参数 `vmware-aiops-mcp` console 保持，
通过 CLI 的 mcp 子命令选择选项。

文件重读始终是未验证历史观察；PID/UUID/时间匹配仍不能证明当前服务生效。
JSON/text 保留 current_effective=unknown；unknown/error 退出2，声明中的不安全配置退出1。
未新增平台 RBAC、可信批准或持久审计保证；Windows ACL 维持 unknown。审计仅 metadata，
不打开/写 SQLite，现有/当前记录及持久写能力保持 unknown。输出不包含 token 名称/摘要、
原配置/路径/异常原文或完整环境。

完整契约以配对 Policy 候选 docs/deployment-check.md 及包内
 deployment_manifest_v1.schema.json / deployment_report_v1.schema.json 为准。
本地合成、实际安装 CLI/SDK stdio 启动、Windows 原生结果在 PR/包中分列。
