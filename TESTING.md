# Testing VMware-AIops

Tests live in `tests/`; this is a product repository, separate from the private handbook.

```sh
make test-setup   # uv sync --locked --all-extras; prepare once before testing
make test         # all local regression, including unmarked tests and local integration
make test-collect # show the same regression selection without executing it
```

Without Make: run the command in the corresponding Makefile target. Dependencies must
already be prepared; test targets use `uv run --no-sync` and never repair the environment.
Use `PYTEST_ARGS="--junitxml=/absolute/path/results.xml"` to save machine-readable results.
AIops additionally needs a sibling `../VMware-Monitor` checkout matching its locked editable dependency.

| Layer | What it proves | Environment |
| --- | --- | --- |
| Local regression | Known contracts and bug regressions; includes unit and local integration | Synthetic data, mocks, temporary files, local CLI/MCP processes |
| Capability | Quality observations, separate from regression acceptance | Synthetic evaluation fixtures; not evidence of a model or real device run |
| Lab / UAT | Actual API compatibility and user outcome | Explicitly authorized real environment; never enabled by `make test` |

`unit` and `integration` markers are partial labels, not exhaustive inventories. Do not
use `-m unit` alone as the full test suite. `lab` is excluded by default even if a lab
environment variable happens to exist. Unknown markers fail collection.

Run optional capability observations with `make test-capability`. Preserve nonzero outcomes separately.

Real-environment instructions belong to the relevant test/module and product setup guide;
there is no universal lab command. Do not guess credentials, targets or write permissions.
No configured environment means NOT RUN for that layer, not a failed unit suite or UAT PASS.
Conversation/model evaluation is also separate from `pytest`; local mocks do not establish it.

For each task record source HEAD and diff identity, interpreter/dependency identity,
command, start/end, exit status, JUnit/log paths, failures/skips and untested layers.
Engineer self-tests, independent review and independent QA must retain their actual attribution.
CI runs the local regression contract; it does not certify lab/UAT. See [中文说明](TESTING-CN.md).

Capability output defaults to a temporary run directory. Set `VMWARE_CAPABILITY_OUTPUT=/absolute/path/scores.json` to retain it. Tracked baseline scores are never implicitly rewritten.
