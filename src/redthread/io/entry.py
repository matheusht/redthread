"""Console entrypoint for RedThread v2 (redthread.io.entry:main)."""

from __future__ import annotations

import sys

from ..surfaces import cli
from . import http_proxy, mcp_proxy

_USAGE = "usage: redthread [--version] {scan,fix,verify,replay,guard,proxy} ..."


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(_USAGE)
        return 0 if args else 2
    cmd = args[0]
    if cmd in ("--version", "-V"):
        print("redthread 2.0.0")
        return 0
    if cmd in ("scan", "fix", "verify", "replay"):
        return cli.main(args)
    if cmd == "guard":
        return mcp_proxy.main(args[1:])
    if cmd == "proxy":
        return http_proxy.main(args[1:])
    print(f"redthread: unknown command {cmd!r}\n{_USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
