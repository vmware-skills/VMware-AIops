# AIops 上下文与错误结果观察

发布包 AIops 2.6.0 与 main `5c438acd` 的 68 工具 manifest 摘要一致：
`aab2fb6f08b8ae2c35572c362cd7b73b3e51605b1c50459911fa7612888198d5`。
以 tiktoken 0.12.0 对完整 tools/list JSON（包含输出 schema）计量，参考窗口保持 16,384。

| 工具面 | 数量 | cl100k_base | o200k_base |
| --- | ---: | ---: | ---: |
| 完整 AIops | 68 | 25,587 | 26,170 |
| 精选中的 AIops 部分 | 1 | 441 | 448 |
| 精选家族工具面 | 3 | 1,445 | 1,472 |

精选复用 marketplace 的 `model_fit_tasks.prompt_payload` 和既有
`mf-confirmed-write-shutdown-preview` 用例。AIops 部分为 `power_off_vm`，其余两项
来自 marketplace 的版本快照；声明的工具引用均存在。此集合适用于该用例，模型完成
任务的质量尚未测量。完整工具面在两种编码下均超过参考窗口；精选工具 JSON 分别剩余
14,939 / 14,912 tokens，宿主说明、对话和工具输出还会占用空间。Llama tokenizer 和
宿主消息封装尚未测量。旧 21,017 估计只取名称、描述和输入 schema，算法及阈值保留。

复跑命令、依赖条件见[英文说明](capability-observations.md)。
[JSON 结果](examples/manifest-budget.json)包含摘要、编码版本、路由模块摘要和工具名。

静态 `tool_failure_payload_quality` 仍为 22.2%：两处字典、一处字符串，提示文本未被
静态解析器展开。说明已明确它衡量 handler 原始语法；30% 下限保留，该能力观察仍失败。
最终 MCP 判定由实际帧检查。

真实 CallToolRequest handler 的 22 项回归通过，覆盖字符串/字典/列表的成功失败、
返回错误封装和空 error 字段。新增成对反例中，捕获后的字符串错误为 `isError=true`，
保留 doctor 修复指令；包含字面 `Error:` 的成功集群数据为 `isError=false`。
这对反例可区分协议行为、原始返回形态及关键词匹配。本轮合成协议用例未复现失败标记
缺陷；任意后端异常和模型理解能力的完整覆盖仍有缺口。


## 六十任务覆盖与预算观察

当前计量使用基于 `a65ce506` 的工作树、marketplace
`d3b3ea8ec4a394de0aacc5a24e0f7f96c5312ea0` 和 tiktoken 0.12.0。JSON保留
Python/依赖版本、锁、脚本、路由模块、任务及工具快照摘要。已有60任务共237次声明引用、
45个不同(server, tool)、40种引用组合；60项均引用齐全，无缺项。

| 工具JSON面 | 工具数 / 样本 | cl100k_base | o200k_base | 超出16,384 |
| --- | --- | ---: | ---: | --- |
| 当前完整AIops | 68 | 25,576 | 26,158 | 9,192 / 9,774 |
| 全家族快照，替换当前AIops | 360 | 129,513 | 132,065 | 113,129 / 115,681 |
| 逐任务AIops精选最大值 | 60完整任务 | 1,016 | 1,029 | 0 / 0 |
| 逐任务家族精选最大值 | 60完整任务 | 2,849 | 2,903 | 0 / 0 |

上表之前为历史单项环境；当前schema和运行环境摘要另署。在同一当前环境运行旧脚本与
新默认入口，原有字段逐项同值。新增覆盖字段区分未声明AIops与声明的AIops全缺；缺项
定位case/server/tool。残缺JSON保留实际计量，但不进入可比较最大值和窗口超额列表；
无完整任务时这些比较为null，不从残缺清单推导完整覆盖或节省。窗口恰好16,384时不超额。

```sh
uv run --no-sync --with tiktoken==0.12.0 python scripts/observe_manifest_budget.py --marketplace ../marketplace --all-cases
uv run --no-sync python -m pytest tests/eval/regression/test_manifest_budget_coverage.py -q
```

`--case`保留原默认值，与`--all-cases`互斥。
[当前默认结果](examples/manifest-budget-current.json)与
[全部60项](examples/manifest-budget-cases.json)记录可复算工具JSON观察；家族精选仍沿原
relevant路径和版本化快照，仅替换当前AIops schema。宿主封装、完整提示/响应上下文、
模型实跑及Llama分词仍未测；这些工具JSON预算与开发代理输入/输出用量分别记账。
路由、评估阈值及前述静态22.2%结果保持原契约。
