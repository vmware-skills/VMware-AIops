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


## Sixty-task coverage and budget observation

The current measurement uses the checkout based on `a65ce506` and marketplace
`d3b3ea8ec4a394de0aacc5a24e0f7f96c5312ea0`, with tiktoken 0.12.0. The JSON
records Python/dependency versions, the lock, script, routing module, cases and
tool-snapshot hashes. It measures 60 existing task templates: 237 declared
references, 45 distinct (server, tool) pairs and 40 reference sets. All 60 cases
have complete reference coverage; no reference is missing.

| Tool JSON surface | Tools / population | cl100k_base | o200k_base | Excess over 16,384 |
| --- | --- | ---: | ---: | --- |
| Current full AIops | 68 | 25,576 | 26,158 | 9,192 / 9,774 |
| Full snapshot family, with current AIops | 360 | 129,513 | 132,065 | 113,129 / 115,681 |
| Maximum selected AIops | 60 complete cases | 1,016 | 1,029 | 0 / 0 |
| Maximum selected family | 60 complete cases | 2,849 | 2,903 | 0 / 0 |

The earlier table is the historical single-case environment. Current schemas
and runtime hashes are recorded separately. Running the original script and the
updated default in the same current environment produces identical original
fields. New coverage fields distinguish a case with no AIops declaration from
a case whose declared AIops tools are all missing. Missing references include
case/server/tool; partial JSON remains measurable, but incomplete cases are
excluded from comparable maxima and window-excess lists. With no complete cases,
those comparisons are null. No saving or complete coverage is inferred from a
partial list. Exactly 16,384 is within the reference window; excess is strictly above.

```sh
uv run --no-sync --with tiktoken==0.12.0 python scripts/observe_manifest_budget.py --marketplace ../marketplace --all-cases
uv run --no-sync python -m pytest tests/eval/regression/test_manifest_budget_coverage.py -q
```

`--case` retains its original default; it is mutually exclusive with `--all-cases`.
The [current default](examples/manifest-budget-current.json) and
[all sixty cases](examples/manifest-budget-cases.json) are independently
recomputable tool-JSON observations. Family tools use the existing relevant
selection and versioned snapshots, with current AIops schemas substituted.
Host framing, prompt/response context, model execution and Llama tokenization
remain unmeasured. These tokenizer counts are separate from development-agent
input/output usage. Routing, evaluation thresholds and the static 22.2% result
above are unchanged.
