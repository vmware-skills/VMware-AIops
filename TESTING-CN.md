# VMware-AIops 测试入口

测试位于 `tests/`，本仓是产品仓库，与私有 handbook 分开。

```sh
make test-setup   # 按锁准备依赖，测试前单独执行
make test         # 全部本地回归，包含未标记用例和本地集成
make test-collect # 只收集同一组回归，不执行
```

没有 Make 时执行 Makefile 对应命令。测试使用 `uv run --no-sync`，不会隐式同步或修复依赖。
可传 `PYTEST_ARGS="--junitxml=/绝对路径/results.xml"` 保存结果。
AIops 另需相邻 `../VMware-Monitor`，版本必须匹配锁文件中的 editable 依赖。

- 本地回归：单元、模拟组件、临时数据库、真实本地 CLI/MCP 进程；不证明真机兼容性。
- 能力评估：合成夹具的质量观察，与回归闸门分开；不等于真实模型验收。
- 真机/UAT：需要明确授权、配置和验收步骤；`make test` 永不启用。

`unit`/`integration` 标记不是完整分类，不能只跑 `-m unit` 就声称全套通过。
默认排除 `lab` 和 `capability`，未知 marker 直接报错。

能力观察用 `make test-capability`，非零结果单独保留。

真机步骤按具体模块与配置指南执行，没有通用真机命令；不得猜测目标、凭据和写权限。
缺环境只把真机层记为未运行，不替代本地测试，也不冒充 UAT 通过。对话/模型评估另行记录。

CI 只验证本地回归。
英文正本：[TESTING.md](TESTING.md)。

能力评分默认写临时运行目录；设置 `VMWARE_CAPABILITY_OUTPUT=/绝对路径/scores.json` 可保留结果，不再隐式改写已跟踪基线。

[上下文预算与协议错误观察](docs/capability-observations-CN.md)提供 tokenizer 复跑命令及静态形态评分的适用范围。

Windows路径测试在缺少符号链接权限1314或POSIX FIFO能力时列为跳过。POSIX mode断言与Windows权限unknown分列；NTFS ACL及竞态替换保护仍需独立实证。
