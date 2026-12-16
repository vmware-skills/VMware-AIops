# AIops context and error observations

AIops 2.6.0's published package and main `5c438acd` produce the same 68-tool
manifest hash: `aab2fb6f08b8ae2c35572c362cd7b73b3e51605b1c50459911fa7612888198d5`.
The measurements below tokenize canonical UTF-8 tools/list JSON (all tool fields,
including output schemas), with tiktoken 0.12.0. The reference window stays 16,384.

| Tool surface | Tools | cl100k_base | o200k_base |
| --- | ---: | ---: | ---: |
| Complete AIops manifest | 68 | 25,587 | 26,170 |
| Selected AIops contribution | 1 | 441 | 448 |
| Routed family manifest | 3 | 1,445 | 1,472 |

Selection reuses marketplace `model_fit_tasks.prompt_payload` with the existing
`mf-confirmed-write-shutdown-preview` case. Its AIops contribution is
`power_off_vm`; the other two tools come from marketplace's versioned snapshots.
No route reference was missing. This is a task-specific subset: it covers that
case's declared tool references, and does not measure model task quality.
The complete manifest exceeds the reference window under both named encodings.
The routed tool JSON leaves 14,939 / 14,912 tokens respectively, before host
instructions, conversation and tool output. Llama tokenization and host chat
framing remain unmeasured. The prior 21,017-token estimate uses a different
estimator over name/description/input schema; its threshold remains unchanged.

Reproduce from a prepared checkout with the locked sibling Monitor dependency:

```sh
uv run --no-sync --with tiktoken==0.12.0 python scripts/observe_manifest_budget.py --marketplace ../marketplace
uv run --no-sync python -m pytest tests/eval/regression/test_mcp_frame_marks_failures.py -q
```

The [JSON observation](examples/manifest-budget.json) records exact hashes,
encoding versions, routing module hash and the selected tool names.

The static `tool_failure_payload_quality` remains 22.2% (two dict returns,
one string return; no statically resolved hint). It grades raw handler syntax.
Its documentation now labels that scope explicitly. The 30% floor is retained;
this capability observation continues to fail. A low syntax score does not
classify the final MCP verdict.

The real CallToolRequest handler's 22 regression controls passed, including
string/dict/list failures and successes, returned error envelopes and falsy error
keys. In the added paired counterexample, a caught string failure had
`isError=true` and retained its doctor instructions; successful cluster data
containing the literal `Error:` had `isError=false`. That pair distinguishes
frame behavior from both raw payload shape and keyword matching. No runtime
failure-flag defect was reproduced in these synthetic protocol cases. Complete
coverage of arbitrary backend failures and model interpretation remains open.

[中文](capability-observations-CN.md)
