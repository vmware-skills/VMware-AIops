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
