"""Measure actual tools/list JSON with named tokenizers and marketplace routing.

Run with tiktoken==0.12.0 installed; no tool is executed.
"""
import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import sys
from pathlib import Path

from vmware_aiops.mcp_server.server import mcp

ENCODINGS = ("cl100k_base", "o200k_base")
REFERENCE_CONTEXT = 16384
DEFAULT_CASE = "mf-confirmed-write-shutdown-preview"


def serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def measure(value):
    import tiktoken

    raw = serialize(value)
    return {"sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "bytes": len(raw.encode()),
            "tokens": {name: len(tiktoken.get_encoding(name).encode(raw))
                       for name in ENCODINGS}}


def observe_case(case_id, case, manifest, catalog, routing):
    refs = case["task_template"]["tools"]
    missing = [r for r in refs if (r["server"], r["tool"]) not in catalog]
    payload = routing.prompt_payload(case, "relevant", catalog)
    names = {t["name"] for t in payload["tools"] if t["server"] == "vmware-aiops"}
    selected = [t for t in manifest if t["name"] in names]
    return {
        "selected_aiops_tools": sorted(names), "selected_aiops_manifest": measure(selected),
        "routing_case": case_id, "case_sha256": routing.case_digest(case),
        "routed_tool_refs": [{k: t[k] for k in ("server", "name", "version")}
                             for t in payload["tools"]],
        "missing_route_refs": missing, "routed_family_tool_count": len(payload["tools"]),
        "routed_family_manifest": measure(payload["tools"]),
        "declared_tool_refs": refs,
        "reference_coverage": {
            "declared_count": len(refs), "resolved_count": len(refs) - len(missing),
            "complete": not missing,
            "missing": [{"case_id": case_id, **r} for r in missing]},
        "budget_comparison": "complete" if not missing else "incomplete_references",
    }


def summarize(rows):
    complete = [r for r in rows if r["reference_coverage"]["complete"]]
    refs = [[(r["server"], r["tool"]) for r in c["declared_tool_refs"]] for c in rows]
    fields = ("selected_aiops_manifest", "routed_family_manifest")
    return {
        "case_count": len(rows), "declared_reference_count": sum(map(len, refs)),
        "unique_reference_count": len({r for case in refs for r in case}),
        "distinct_reference_sets": len({frozenset(case) for case in refs}),
        "complete_case_count": len(complete), "incomplete_case_count": len(rows) - len(complete),
        "missing_references": [ref for row in rows for ref in row["reference_coverage"]["missing"]],
        "comparison_scope": "complete_cases_only",
        "max_tokens": {
            field: {encoding: max((r[field]["tokens"][encoding] for r in complete), default=None)
                    for encoding in ENCODINGS} for field in fields},
        "over_reference_context": {
            field: {encoding: [r["routing_case"] for r in complete
                               if r[field]["tokens"][encoding] > REFERENCE_CONTEXT]
                    if complete else None for encoding in ENCODINGS} for field in fields},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--marketplace", type=Path, required=True)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", default=DEFAULT_CASE)
    selection.add_argument("--all-cases", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.marketplace / "model-fit"))
    import model_fit_tasks as routing

    tools = asyncio.run(mcp.list_tools())
    manifest = [t.model_dump(mode="json", exclude_none=True) for t in tools]
    catalog = {k: v for k, v in routing.catalog().items() if k[0] != "vmware-aiops"}
    version = importlib.metadata.version("vmware-aiops")
    for tool in manifest:
        catalog[("vmware-aiops", tool["name"])] = {
            "server": "vmware-aiops", "version": version, **tool}
    common = {
        "aiops_version": version, "tokenizer_version": importlib.metadata.version("tiktoken"),
        "reference_context": REFERENCE_CONTEXT, "full_tool_count": len(tools),
        "full_wire_manifest": measure(manifest),
        "routing_module_sha256": hashlib.sha256(Path(routing.__file__).read_bytes()).hexdigest(),
        "note": "AIops schemas are current; other routed servers use marketplace snapshots. "
                "Named encodings measure tool JSON only; host framing and Llama tokens "
                "remain unmeasured.",
    }
    case_map = routing.cases()
    if args.all_cases:
        rows = [observe_case(key, case_map[key], manifest, catalog, routing)
                for key in sorted(case_map)]
        full_family = routing.prompt_payload(next(iter(case_map.values())), "all", catalog)["tools"]
        result = {**common, "mode": "all_cases", "cases": rows, "summary": summarize(rows),
                  "full_family_tool_count": len(full_family),
                  "full_family_manifest": measure(full_family)}
    else:
        result = {**common,
                  **observe_case(args.case, case_map[args.case], manifest, catalog, routing)}
    result["inputs"] = {
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "python_version": sys.version.split()[0],
        "dependency_versions": {name: importlib.metadata.version(name)
                                for name in ("vmware-policy", "mcp", "pydantic")},
        "lock_sha256": hashlib.sha256(
            (Path(__file__).resolve().parents[1] / "uv.lock").read_bytes()).hexdigest(),
        "marketplace_files": {name: hashlib.sha256(
            (args.marketplace / "model-fit" / name).read_bytes()).hexdigest()
            for name in ("model_fit_tasks.py", "cases.jsonl", "model_fit_tools.json")},
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
