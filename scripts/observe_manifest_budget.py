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

import tiktoken

from vmware_aiops.mcp_server.server import mcp


def serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def measure(value):
    raw = serialize(value)
    return {"sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "bytes": len(raw.encode()),
            "tokens": {name: len(tiktoken.get_encoding(name).encode(raw))
                       for name in ("cl100k_base", "o200k_base")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--marketplace", type=Path, required=True)
    parser.add_argument("--case", default="mf-confirmed-write-shutdown-preview")
    args = parser.parse_args()
    sys.path.insert(0, str(args.marketplace / "model-fit"))
    import model_fit_tasks as routing

    tools = asyncio.run(mcp.list_tools())
    manifest = [t.model_dump(mode="json", exclude_none=True) for t in tools]
    catalog = routing.catalog()
    catalog = {k: v for k, v in catalog.items() if k[0] != "vmware-aiops"}
    for tool in manifest:
        catalog[("vmware-aiops", tool["name"])] = {
            "server": "vmware-aiops", "version": importlib.metadata.version("vmware-aiops"),
            **tool}
    case = routing.cases()[args.case]
    payload = routing.prompt_payload(case, "relevant", catalog)
    names = {t["name"] for t in payload["tools"] if t["server"] == "vmware-aiops"}
    selected = [t for t in manifest if t["name"] in names]
    assert selected, "route selected no AIops tools"
    refs = case["task_template"]["tools"]
    missing = [r for r in refs if (r["server"], r["tool"]) not in catalog]
    result = {"aiops_version": importlib.metadata.version("vmware-aiops"),
              "tokenizer_version": importlib.metadata.version("tiktoken"),
              "reference_context": 16384, "full_tool_count": len(tools),
              "full_wire_manifest": measure(manifest),
              "selected_aiops_tools": sorted(names), "selected_aiops_manifest": measure(selected),
              "routing_case": args.case, "case_sha256": routing.case_digest(case),
              "routed_tool_refs": [{k: t[k] for k in ("server", "name", "version")}
                                   for t in payload["tools"]],
              "routing_module_sha256": hashlib.sha256(
                  Path(routing.__file__).read_bytes()).hexdigest(),
              "missing_route_refs": missing, "routed_family_tool_count": len(payload["tools"]),
              "routed_family_manifest": measure(payload["tools"]),
              "note": "AIops schemas are current; other routed servers use marketplace snapshots. "
                      "Named encodings measure tool JSON only; host framing and Llama tokens "
                      "remain unmeasured."}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
