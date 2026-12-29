"""Local-only deployment report entry; do not import product configuration."""

from __future__ import annotations

import sys

from vmware_policy import cli_local


@cli_local("reads only local deployment evidence")
def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["--help"], ["-h"]):
        print("Usage: vmware-aiops-deployment-check --manifest FILE [--format json|text]")
        print(
            "Read local deployment evidence. Actual checks require the reviewed "
            "paired Policy candidate."
        )
        return 0
    try:
        from vmware_policy.preflight import main as check
    except ImportError:
        print(
            "Deployment report support is unavailable. Install the reviewed paired "
            "Policy candidate from the acceptance kit, then retry this local check.",
            file=sys.stderr,
        )
        return 2
    try:
        result = check(args, skill="aiops")
    except Exception:
        print(
            "Deployment check failed. Check the local input and paired candidate installation.",
            file=sys.stderr,
        )
        return 2
    if type(result) is not int or result not in (0, 1, 2):
        print(
            "Deployment check returned an unsupported result; inspect the paired candidate.",
            file=sys.stderr,
        )
        return 2
    return result


if __name__ == "__main__":
    raise SystemExit(main())
